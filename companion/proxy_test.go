package main

import (
	"io"
	"net"
	"strings"
	"testing"
	"time"
)

func TestMatchesVersionRequest(t *testing.T) {
	if m, p := matchesVersionRequest([]byte("GET /nas-photos-companion/version HTTP/1.1\r\nHost: x\r\n\r\n")); !m || p {
		t.Fatalf("expected match for HTTP/1.1, got matched=%v possible=%v", m, p)
	}
	if m, p := matchesVersionRequest([]byte("GET /nas-photos-companion/version HTTP/1.0\r\n")); !m || p {
		t.Fatalf("expected match for HTTP/1.0, got matched=%v possible=%v", m, p)
	}
	if m, p := matchesVersionRequest([]byte("GET /nas-photos-")); m || !p {
		t.Fatalf("expected partial prefix to stay possible, got matched=%v possible=%v", m, p)
	}
	if m, p := matchesVersionRequest([]byte("GET /api/assets HTTP/1.1\r\n")); m || p {
		t.Fatalf("expected immediate mismatch for /api/assets, got matched=%v possible=%v", m, p)
	}
	if m, p := matchesVersionRequest([]byte("POST /nas-photos-companion/version HTTP/1.1\r\n")); m || p {
		t.Fatalf("expected immediate mismatch for POST, got matched=%v possible=%v", m, p)
	}
	if m, p := matchesVersionRequest([]byte("GET /nas-photos-companion/version2 HTTP/1.1\r\n")); m || p {
		t.Fatalf("expected mismatch for version2, got matched=%v possible=%v", m, p)
	}
}

func TestHandleConnVersionSplitWrites(t *testing.T) {
	c1, c2 := net.Pipe()
	done := make(chan struct{})
	go func() {
		handleConn(c2, "127.0.0.1:1", "1.0.0")
		close(done)
	}()

	// Send the version request split across small writes without waiting for headers.
	_, _ = c1.Write([]byte("GET /nas-photos-"))
	_, _ = c1.Write([]byte("companion/version HTTP/1.1\r\n"))

	resp, err := io.ReadAll(c1)
	if err != nil {
		t.Fatalf("read failed: %v", err)
	}
	if !strings.HasPrefix(string(resp), "HTTP/1.1 200 OK\r\n") || !strings.HasSuffix(string(resp), "\r\n\r\n1.0.0\n") {
		t.Fatalf("unexpected response: %q", string(resp))
	}
	_ = c1.Close()
	<-done
}

func TestHandleConnPassThroughImmediately(t *testing.T) {
	upLn, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer upLn.Close()

	go func() {
		conn, err := upLn.Accept()
		if err != nil {
			return
		}
		defer conn.Close()
		got, _ := io.ReadAll(conn)
		_, _ = conn.Write([]byte("ECHO:" + string(got)))
	}()

	proxyLn, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer proxyLn.Close()
	go func() {
		conn, err := proxyLn.Accept()
		if err != nil {
			return
		}
		handleConn(conn, upLn.Addr().String(), "1.0.0")
	}()

	cli, err := net.Dial("tcp", proxyLn.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	defer cli.Close()
	_ = cli.SetDeadline(time.Now().Add(2 * time.Second))

	// Does NOT end in newline: must still forward immediately without waiting for a line.
	if _, err := cli.Write([]byte("POST /api/assets")); err != nil {
		t.Fatal(err)
	}
	if tc, ok := cli.(*net.TCPConn); ok {
		_ = tc.CloseWrite()
	}
	got, err := io.ReadAll(cli)
	if err != nil {
		t.Fatal(err)
	}
	if string(got) != "ECHO:POST /api/assets" {
		t.Fatalf("unexpected pass-through reply: %q", string(got))
	}
}

func TestHandleConnVersionOverTCPSplitWithHeaders(t *testing.T) {
	proxyLn, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer proxyLn.Close()
	go func() {
		conn, err := proxyLn.Accept()
		if err != nil {
			return
		}
		handleConn(conn, "127.0.0.1:1", "1.0.0")
	}()

	cli, err := net.Dial("tcp", proxyLn.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	defer cli.Close()
	_ = cli.SetDeadline(time.Now().Add(2 * time.Second))

	// Send request line first, then remaining headers in a second TCP write (no RST should drop the 200 OK).
	if _, err := cli.Write([]byte("GET /nas-photos-companion/version HTTP/1.1\r\n")); err != nil {
		t.Fatal(err)
	}
	time.Sleep(15 * time.Millisecond)
	_, _ = cli.Write([]byte("Host: companion\r\nConnection: close\r\n\r\n"))
	if tc, ok := cli.(*net.TCPConn); ok {
		_ = tc.CloseWrite()
	}

	got, err := io.ReadAll(cli)
	if err != nil {
		t.Fatalf("read failed (possible RST): %v", err)
	}
	if !strings.HasPrefix(string(got), "HTTP/1.1 200 OK\r\n") || !strings.HasSuffix(string(got), "\r\n\r\n1.0.0\n") {
		t.Fatalf("unexpected response: %q", string(got))
	}
}

func TestHandleConnBinaryAndPartialPrefixPassThrough(t *testing.T) {
	cases := []struct {
		name   string
		chunks [][]byte
		want   string
	}{
		{
			name:   "binary TLS ClientHello diverges on byte 1",
			chunks: [][]byte{{0x16, 0x03, 0x01, 0x00, 0x05}},
			want:   string([]byte{0x16, 0x03, 0x01, 0x00, 0x05}),
		},
		{
			name:   "partial prefix match followed by divergence forwards all buffered bytes",
			chunks: [][]byte{[]byte("GET /nas-photos-"), []byte("other HTTP/1.1\r\n")},
			want:   "GET /nas-photos-other HTTP/1.1\r\n",
		},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			upLn, err := net.Listen("tcp", "127.0.0.1:0")
			if err != nil {
				t.Fatal(err)
			}
			defer upLn.Close()
			go func() {
				conn, err := upLn.Accept()
				if err != nil {
					return
				}
				defer conn.Close()
				got, _ := io.ReadAll(conn)
				_, _ = conn.Write(got)
			}()

			proxyLn, err := net.Listen("tcp", "127.0.0.1:0")
			if err != nil {
				t.Fatal(err)
			}
			defer proxyLn.Close()
			go func() {
				conn, err := proxyLn.Accept()
				if err != nil {
					return
				}
				handleConn(conn, upLn.Addr().String(), "1.0.0")
			}()

			cli, err := net.Dial("tcp", proxyLn.Addr().String())
			if err != nil {
				t.Fatal(err)
			}
			defer cli.Close()
			_ = cli.SetDeadline(time.Now().Add(2 * time.Second))
			for _, chunk := range tc.chunks {
				if _, err := cli.Write(chunk); err != nil {
					t.Fatal(err)
				}
				time.Sleep(10 * time.Millisecond)
			}
			if tcp, ok := cli.(*net.TCPConn); ok {
				_ = tcp.CloseWrite()
			}
			got, err := io.ReadAll(cli)
			if err != nil {
				t.Fatal(err)
			}
			if string(got) != tc.want {
				t.Fatalf("got %q, want %q", string(got), tc.want)
			}
		})
	}
}
