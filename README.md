<img src="icon.png" width="128" alt="NAS Photos icon">

# NAS Photos

NAS Photos is an iPhone and iPad app for the photo library on your own NAS. It shows your device's
photos and your NAS library in one timeline, and backs up your device's photos to your NAS
automatically. It works with [Immich](https://immich.app), the photo server you run on your NAS.

- App Store: <https://apps.apple.com/app/id6842552764>
- Website and set-up guide: <https://myobligatoryllc.com/nas-photos>
- Questions and answers: <https://myobligatoryllc.com/nas-photos/faq>
- Privacy policy: <https://myobligatoryllc.com/nas-photos/privacy>
- Email: support@myobligatoryllc.com

## Report a problem or ask for a feature

[Open an issue](https://github.com/myobligatoryllc/nas-photos/issues/new/choose), or send an email.

**Issues are public.** Please don't post your server's address, connect code, email address or
password in one, and check screenshots for them too.

## What is in this repository

The app's own code is not here. This repository holds the parts that run outside the app, so
that anyone can read exactly what they do:

- [`relay/`](relay): the upload relay at `nas-photos-upload.myobligatoryllc.com`
  (`upload.nasphotos.app` for versions 1.0 to 1.2). iOS can back up photos while the
  app is closed only by sending them to one fixed web address. The relay is that address, and
  passes each photo straight on to your NAS as it arrives. It doesn't store photos, and doesn't
  write connect codes or sign-ins to its log.
- [`companion/`](companion): the Docker companion image you run on your NAS beside Immich.
  Apps up to 1.3 set up an earlier companion, whose code is in
  [nasphotos/nas-photos](https://github.com/nasphotos/nas-photos).
- [`server/`](server) and [`scripts/`](scripts): what sets up our server and keeps it up to date,
  and what makes a release.

## How changes go live

Every change is [tested automatically](.github/workflows/checks.yml). Our server installs only
releases that are signed with our key and have passed those tests. The release it is running now
is shown at <https://nasphotos.app/deploy.json>.

## Licence

The code is under the [MIT licence](LICENSE). The NAS Photos name and icon are not.

NAS Photos is not made by, or affiliated with, Immich or any NAS maker.
