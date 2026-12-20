// Run against a local production build with Playwright available on NODE_PATH.
// npm run build && npm run preview -- --port 7792
// In a second shell run node qa/desktop-ui.cjs
// All browser sessions use synthetic Tauri responses. No user data is required.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.CHROMIUM_BIN,
  });
  for (const theme of ["light", "dark"]) {
    const page = await browser.newPage({
      viewport: { width: 740, height: 480 },
      colorScheme: theme,
    });
    const errors = [];
    page.on("pageerror", (e) => errors.push(e.message));
    await page.addInitScript((theme) => {
      const tab = location.hash.slice(1);
      const config = {
        theme,
        provider: "gemini",
        model: "my-custom-model",
        live_provider: "auto",
        mode: tab === "popover" ? "background" : "drive",
        capture_mode: "full-screen",
        live_hotkey: "Ctrl+Space",
        ptt_hotkey: "Alt+Space",
        brain_port: 8765,
        local_base_url: "http://localhost:11434",
        confirmations: true,
        autostart: true,
        drive_consent: true,
        onboarding_done: true,
      };
      const data = {
        get_settings: config,
        get_snapshot: {
          brain: {
            state: "running",
            verified: true,
            notes: [],
            url: "http://localhost:8765",
          },
          recent_tasks: [],
          transcript: [],
          pending_confirm:
            tab === "confirm"
              ? {
                  confirm_id: "x",
                  summary: "Review this action. ".repeat(40),
                  countdown_s: 2,
                }
              : null,
        },
        list_history: [],
        list_routines: [],
        list_audio_devices: { inputs: [], outputs: [] },
        list_target_apps: [],
        fetch_provider_models: [],
        list_provider_keys: [
          "gemini",
          "groq",
          "openrouter",
          "nvidia",
          "openai",
          "anthropic",
          "qwen",
        ].map((id) => ({
          id,
          label: id,
          stored: id === "gemini",
          env_var: id + "_API_KEY",
        })),
      };
      window.replies = [];
      window.__TAURI_INTERNALS__ = {
        metadata: {
          currentWindow: { label: tab },
          currentWebview: { label: tab },
        },
        transformCallback: () => 1,
        unregisterCallback: () => {},
        invoke: async (cmd, args) => {
          if (cmd === "save_settings") Object.assign(config, args.settings);
          if (cmd === "reply_confirm") window.replies.push(args.approved);
          return data[cmd] ?? 1;
        },
      };
      window.__TAURI_EVENT_PLUGIN_INTERNALS__ = { unregisterListener() {} };
    }, theme);
    const url = "http://localhost:7792/#";
    await page.goto(url + "settings");
    await page.waitForSelector("nav");
    assert.equal(
      await page.locator("main select").first().inputValue(),
      "my-custom-model",
    );
    await page.getByText("Add key", { exact: true }).first().click();
    await page.waitForSelector("[role=dialog]");
    await page.keyboard.press("Escape");
    await page.waitForSelector("[role=dialog]", { state: "detached" });
    for (const dest of [
      "Providers",
      "Audio",
      "Shortcuts",
      "Safety",
      "General",
    ]) {
      await page.locator("nav").getByText(dest, { exact: true }).click();
      assert(
        await page
          .locator("main")
          .evaluate((m) => m.scrollWidth <= m.clientWidth + 1),
        dest + " horizontal overflow",
      );
    }
    const opposite = theme === "light" ? "dark" : "light";
    await page.getByRole("button", { name: opposite, exact: true }).click();
    await page.waitForFunction(
      (t) => document.documentElement.dataset.theme === t,
      opposite,
    );
    await page.getByRole("button", { name: "system", exact: true }).click();
    await page.waitForFunction(
      (t) => document.documentElement.dataset.theme === t,
      theme,
    );
    await page.emulateMedia({ colorScheme: opposite });
    await page.waitForFunction(
      (t) => document.documentElement.dataset.theme === t,
      opposite,
    );
    await page.setViewportSize({ width: 680, height: 420 });
    await page.goto(url.replace("#", "?library#") + "history");
    await page.getByText("Routines", { exact: true }).click();
    const save = page.getByRole("button", { name: "Save routine" });
    assert(await save.isDisabled());
    await page.getByLabel("Routine name").fill("Test");
    await page.getByLabel("Routine instructions").fill("Open my calendar");
    assert(await save.isEnabled());
    await page.setViewportSize({ width: 460, height: 290 });
    await page.goto(url.replace("#", "?deadline#") + "confirm");
    await page.waitForSelector("#confirm-summary");
    assert(
      await page
        .locator("#confirm-summary")
        .evaluate(
          (el) => el.clientHeight > 40 && el.scrollHeight > el.clientHeight,
        ),
    );
    await page.waitForFunction(() => window.replies.length > 0);
    assert.deepEqual(await page.evaluate(() => window.replies), [false]);
    await page.goto(url.replace("#", "?approve#") + "confirm");
    await page.getByRole("button", { name: "Approve" }).click();
    await page.keyboard.press("Enter");
    assert.deepEqual(await page.evaluate(() => window.replies), [true]);
    await page.setViewportSize({ width: 680, height: 196 });
    await page.goto(url.replace("#", "?modes#") + "popover");
    await page.getByRole("button", { name: "Choose control mode" }).click();
    const picker = page.getByLabel("Target app", { exact: true });
    await picker.waitFor();
    const notes = page.locator(".ff-mode-note");
    assert.equal(await notes.count(), 4);
    for (const item of [...(await notes.all()), picker, page.locator(".ff-modes")]) {
      assert(
        await item.evaluate((el) => {
          const r = el.getBoundingClientRect();
          return (
            r.height > 0 && r.top >= 0 && r.bottom <= innerHeight &&
            r.left >= 0 && r.right <= innerWidth &&
            el.scrollHeight <= el.clientHeight + 1
          );
        }),
      );
    }
    assert.deepEqual(errors, []);
    console.log(theme, "passed");
    await page.close();
  }
  await browser.close();
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
