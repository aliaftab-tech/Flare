# Windows preview updates

Preview 4 is the first build that checks for an update. Install it manually once. The Flare popover checks on startup and every six hours while running. A newer verified preview adds an **Update & restart** button to the header. Finish active work first. The button downloads the installer, verifies it, closes Flare, runs setup for the current Windows account and relaunches Flare. A blocked or offline check leaves the app usable. No microphone or screen data is sent to the feed.

## Publishing a preview

Keep the original Ed25519 private key in a secure backup outside the repository, package and download folder. Losing it requires a manual upgrade to distribute a new trusted public key. The feed signature is separate from Windows Authenticode.

1. Increment CURRENT in src/freefall/desktop_update.py and DisplayVersion in preview.nsi together. The channel supports 0.4.1-preview.N only.
2. Build the Windows app with the updated Python package in brain/python/Lib/site-packages. Package it as Flare-Setup-PreviewN.exe with preview.nsi. Apply Authenticode before generating the feed if available.
3. From a development environment with the project installed, run `python scripts/sign_preview.py PRIVATE_KEY_PATH OUTPUT_DIRECTORY`. This produces latest.json alongside the installer.
4. After approval, publish the versioned installer and latest.json together at the root of the windows-preview-downloads branch of aliaftab-tech/Flare. Keep previous installers in place. A GitHub Release alone will not change the feed.
5. Test from the previous version on Windows x64. Check the popover, click once, confirm relaunch, check Installed Apps and verify that saved settings remain. Verify a second launch offers no update. Test a rejected download in an isolated staging environment before public rollout.

The feed is fetched from raw.githubusercontent.com. If that host is inaccessible, users can install the approved installer manually.
