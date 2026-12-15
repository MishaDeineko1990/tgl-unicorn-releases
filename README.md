# TGL Unicorn — app releases

This repository holds only signed Android APK releases of the TGL Unicorn app, so the app can find updates without a token. The source code is private.

- Release tags: `app-vX.Y.Z+B` (B = Android build number, grows every release).
- Every release has `tgl-unicorn-X.Y.Z-B.apk` and `tgl-unicorn-X.Y.Z-B.apk.sha256`; the app checks the SHA-256 before it installs.
- The app works only inside the owner's private network; downloading the APK gives no access to anything.

## Українською

Тут лише підписані APK застосунку TGL Unicorn, щоб застосунок сам знаходив оновлення без токена. Код — приватний. Теги `app-vX.Y.Z+B`; до кожного APK — файл `.sha256`, застосунок звіряє його перед встановленням. Застосунок працює лише в приватній мережі власника.
