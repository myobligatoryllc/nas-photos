package main

import (
	"bytes"
	"context"
	"errors"
	"flag"
	"fmt"
	"io"
	"net"
	"os"
	"os/signal"
	"syscall"
	"time"
)

// version is stamped at image build time via -ldflags "-X main.version=X.Y.Z".
var version = "dev"

var (
	wantHTTP11 = []byte("GET /nas-photos-companion/version HTTP/1.1\r\n")
	wantHTTP10 = []byte("GET /nas-photos-companion/version HTTP/1.0\r\n")
	wantLF11   = []byte("GET /nas-photos-companion/version HTTP/1.1\n")
	wantLF10   = []byte("GET /nas-photos-companion/version HTTP/1.0\n")
	maxProbe   = len(wantHTTP11)
)

func main() {
	listenAddr := flag.String("listen", "127.0.0.1:0", "loopback address to listen on")
	portFile := flag.String("port-file", "", "file to write bound host:port to")
	target := flag.String("target", "", "upstream Immich host:port (defaults to TARGET env or 127.0.0.1:2283)")
	flag.Parse()

	upstream := *target
	if upstream == "" {
		upstream = os.Getenv("TARGET")
	}
	if upstream == "" {
		upstream = "127.0.0.1:2283"
	}

	ln, err := net.Listen("tcp", *listenAddr)
	if err != nil {
		fmt.Fprintf(os.Stderr, "companion-proxy: listen %s: %v\n", *listenAddr, err)
		os.Exit(1)
	}
	defer ln.Close()

	if *portFile != "" {
		tmp := *portFile + ".part"
		if err := os.WriteFile(tmp, []byte(ln.Addr().String()+"\n"), 0o600); err != nil {
			fmt.Fprintf(os.Stderr, "companion-proxy: write %s: %v\n", tmp, err)
			os.Exit(1)
		}
		if err := os.Rename(tmp, *portFile); err != nil {
			fmt.Fprintf(os.Stderr, "companion-proxy: rename %s: %v\n", *portFile, err)
			os.Exit(1)
		}
	}

	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGTERM, syscall.SIGINT)
	defer stop()
	go func() {
		<-ctx.Done()
		_ = ln.Close()
	}()

	for {
		conn, err := ln.Accept()
		if err != nil {
			if ctx.Err() != nil || errors.Is(err, net.ErrClosed) {
				return
			}
			time.Sleep(50 * time.Millisecond)
			continue
		}
		go handleConn(conn, upstream, version)
	}
}

func matchesVersionRequest(buf []byte) (matched bool, possible bool) {
	candidates := [][]byte{wantHTTP11, wantHTTP10, wantLF11, wantLF10}
	for _, want := range candidates {
		if len(buf) >= len(want) && bytes.Equal(buf[:len(want)], want) {
			return true, false
		}
		if len(buf) < len(want) && bytes.HasPrefix(want, buf) {
			possible = true
		}
	}
	return false, possible
}

func versionResponse(ver string) []byte {
	body := ver + "\n"
	return []byte(fmt.Sprintf(
		"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: %d\r\nConnection: close\r\n\r\n%s",
		len(body), body,
	))
}

func handleConn(client net.Conn, upstream string, ver string) {
	defer client.Close()

	// Compare incoming bytes immediately without setting any read deadline:
	// the moment a byte diverges from `GET /nas-photos-companion/version HTTP/1.x\r\n`,
	// dial upstream and relay verbatim with no timeouts (large video uploads/streams take long).
	var prefix []byte
	buf := make([]byte, 4096)
	var readErr error
	for {
		n, err := client.Read(buf)
		if n > 0 {
			prefix = append(prefix, buf[:n]...)
			matched, possible := matchesVersionRequest(prefix)
			if matched {
				_, _ = client.Write(versionResponse(ver))
				// Half-close write side and briefly drain unread request headers so the kernel sends
				// a clean TCP FIN rather than RST (which could discard the in-flight 200 OK bytes).
				if tc, ok := client.(*net.TCPConn); ok {
					_ = tc.CloseWrite()
				}
				_ = client.SetReadDeadline(time.Now().Add(250 * time.Millisecond))
				_, _ = io.CopyN(io.Discard, client, 4096)
				return
			}
			if !possible || len(prefix) >= maxProbe {
				readErr = err
				break
			}
		}
		if err != nil {
			readErr = err
			break
		}
	}

	if len(prefix) == 0 {
		return
	}

	up, err := net.Dial("tcp", upstream)
	if err != nil {
		return
	}
	defer up.Close()

	if _, err := up.Write(prefix); err != nil {
		return
	}

	done := make(chan struct{}, 2)
	go func() {
		if readErr == nil {
			_, _ = io.Copy(up, client)
		}
		if tc, ok := up.(*net.TCPConn); ok {
			_ = tc.CloseWrite()
		}
		done <- struct{}{}
	}()
	go func() {
		_, _ = io.Copy(client, up)
		if tc, ok := client.(*net.TCPConn); ok {
			_ = tc.CloseWrite()
		}
		done <- struct{}{}
	}()
	<-done
	<-done
}
