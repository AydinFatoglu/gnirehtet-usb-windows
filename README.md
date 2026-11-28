# Gnirehtet USB Internet for Windows

A Windows service, standalone executable and desktop GUI for supervising a single Android device connected through [Gnirehtet](https://github.com/Genymobile/gnirehtet).

The supervisor keeps ADB discovery, the Gnirehtet relay, reverse tunnel and Android client lifecycle separate. It reconnects the configured device without stopping unrelated ADB devices or processes.

## Features

- Native Windows service running under LocalSystem
- Standalone console and GUI builds
- Automatic USB reconnect and controlled recovery
- Explicit single-device targeting
- ADB authorization handling for Windows services
- Bounded, rotating logs and state ownership checks
- No RNDIS, ICS, firewall or Android USB-mode changes

## Documentation

The complete setup, build, security and recovery documentation is available in [README_TR.md](README_TR.md) (Turkish).

Before building, copy `config.example.json` to the ignored `config.json`, set `device_serial`, and provide the Gnirehtet runtime plus Android SDK platform-tools. `GNIREHTET_RUNTIME` and `ANDROID_SDK_ROOT` may be used to override their locations.

## License

Project source code is licensed under Apache License 2.0. Gnirehtet and Android platform-tools remain governed by their respective upstream licenses and are not stored in this repository.
