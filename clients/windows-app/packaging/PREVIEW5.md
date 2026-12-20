# Preview 5 verification

The installer is a per-user x64 build. Quit Flare from the tray before running setup. Existing Preview 4 installations can receive Preview 5 through the updater once the signed feed is published. The Windows installer itself has no Authenticode signature.

## Automated coverage

- The live session tests simulate an 800 × 600 window. A Shorts request opens the feed and positions the overlay at (400, 300). “Upar” issues one negative wheel notch. A subsequent gold-price search ends feed mode. A duplicate tool call at each step produces no additional command.
- A stale or private frame cannot verify a result. An unconfirmed open stops a Windows Live Drive batch before typing. A fresh frame indicates a repaint. It does not identify the destination or prove the correct result.
- Fake interruption events cancel pending live actions before the next line. A system-level cancellation cannot undo a message already delivered to a window.
- The audio tests use simulated levels at several packet sizes. They check recovery after steady playback, short clicks and pauses. Energy detection cannot separate a singer or a second speaker from the user.

## Windows checks still needed

1. Install in a disposable Windows x64 user account with WebView2. Launch from the Start menu. Keep the real pointer on the left edge. Enable Drive only for the test.
2. Ask for YouTube Shorts. Watch the flame return to the centre. Ask for one scroll, then “upar”. Count the videos and verify that the real pointer and sidebar remain stationary. Check at 100% and 150% scaling.
3. Say “speed mein scroll karo”. Expect a single step. Say “continuous scroll” and check the 0.8× indicator. Say “Flare, bas” and check that movement stops. Repeat with physical keyboard input.
4. Search for gold price. Wait at least 10 seconds, then ask to repeat. Expect a single search before the explicit repeat. Test a slow connection as well.
5. Play music on external speakers. Enable hands-free mode. Try a quiet voice and normal speech. Check for false activations during a minute without speech. Music volume should stay unchanged.
6. Open a harmless multi-step task in a test document. Interrupt it before the second action. Check the transcript and verify that the cancelled action stays cancelled.
7. Use a staging copy of the signed feed to test Preview 4 to 5. Confirm a single click, exit, installation, relaunch and settings persistence. Follow UPDATES.md for future releases.
