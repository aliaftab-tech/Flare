"""Offline checks for generic tool execution, message-send confirmation,
voice interruption safety, and stale-frame protection."""
import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from freefall import instant
from freefall.audio.utterance import clean_transcript, is_stop
from freefall.config import Config
from freefall.live.agent import LiveAgent
from freefall.live.base import LiveEvent
from freefall.live.fake import FakeLiveBackend
from freefall.live.resolve import match_ax
from freefall.server.session import Session
from freefall.types import Frame


@pytest.mark.parametrize("phrase", ["scroll", "scroll karo", "scrool kr", "scroll once", "scroll up karo"])
@pytest.mark.parametrize("width,height", [(320, 240), (801, 601), (1080, 1920), (1920, 1080)])
@pytest.mark.parametrize("where", ["left", "bottom", "outside", "right", "unknown"])
def test_one_wheel_step_at_center(phrase, width, height, where):
    pointer = {"left": (1, 5), "bottom": (10, height - 1), "outside": (-10, -1),
               "right": (width - 1, 1), "unknown": None}[where]
    lines = instant.plan(instant.match(phrase), width, height, pointer)
    distance = -120 if phrase == "scroll up karo" else 120
    assert lines == [f"scroll {width // 2} {height // 2} 0 {distance}"]


@pytest.mark.parametrize("suffix", ["karo", "kr", "kro", "kar", "krdo"])
@pytest.mark.parametrize("direction", ["upar", "up", "ooper", "niche", "down", "neeche"])
@pytest.mark.parametrize("order", ["{} scroll", "scroll {}"])
def test_roman_urdu_single_steps(direction, suffix, order):
    text = order.format(direction) + " " + suffix
    action = instant.match(clean_transcript(text))
    assert action.kind == "scroll"
    assert action.dy == (-120 if direction in {"upar", "up", "ooper"} else 120)


@pytest.mark.parametrize("word", ["bas", "nahi ye nahi", "stop", "cancel", "band karo"])
@pytest.mark.parametrize("prefix", ["", "please ", "hey ", "okay "])
@pytest.mark.parametrize("ending", ["", "!", ".", " please", " [music]"])
def test_only_whole_corrections_stop(word, prefix, ending):
    assert is_stop(prefix + word + ending)
    assert not is_stop(prefix + word + " the timer")


def test_pause_resume_and_browser_back():
    async def run():
        session = Session(Config())
        session.stop = AsyncMock()
        session.label = AsyncMock()
        session.start_instant = lambda text, intent, *args, **kwargs: intent
        await session.start("ruko", user=True)
        session.stop.assert_awaited_once()
        assert await session.start("scroll", user=True) is None
        await session.start("continue", user=True)
        assert not session.voice_paused
        session.state["frontmost_app"] = "chrome.exe"
        assert (await session.start("wapas jao", user=True)).kind == "press"

    asyncio.run(run())


@pytest.mark.parametrize("hz", [110, 220, 330, 440, 880])
@pytest.mark.parametrize("gain", [0, .005, .01, .03, .06])
@pytest.mark.parametrize("voice", ["en_stop", "en_open_type"])
def test_voice_remains_above_silence_gate_with_background_tones(hz, gain, voice):
    from array import array
    from math import sin, tau
    import wave
    from freefall.audio.utterance import heard_speech

    with wave.open(str(Path(__file__).parent / "fixtures" / "voice" / (voice + ".wav"))) as wav:
        rate = wav.getframerate()
        audio = array("h", wav.readframes(wav.getnframes()))
    mixed = array("h", (max(-32768, min(32767, int(sample + gain * 32767 * sin(tau * hz * i / rate))))
                        for i, sample in enumerate(audio)))
    assert heard_speech(mixed.tobytes(), rate)


def test_live_retry_new_id_waits_for_more_speech():
    async def run():
        session = Session(Config())
        agent = LiveAgent(session, FakeLiveBackend(), None, None)
        agent.tool_act = AsyncMock(return_value={"ok": True})
        agent._reply = AsyncMock()
        session.emit = AsyncMock()
        for i in range(3):
            if i == 2:
                await agent._on_event(LiveEvent("transcript_in", text="press tab", final=True))
            await agent._tool(LiveEvent("tool_call", name="act", call_id=str(i), args={"lines": ["press tab"]}))
            await agent._on_event(LiveEvent("turn_complete"))
            assert agent.tool_act.await_count == (2 if i == 2 else 1)
    asyncio.run(run())


def windows_agent():
    session = Session(Config())
    session.platform = "windows"
    session.mode = "drive"
    session.emit = AsyncMock()
    session.ring.push(Frame(b"before", 800, 600, 0, seq=1))
    session.live_act = AsyncMock(return_value=["scroll 400 300 0 120 (ok)"])
    agent = LiveAgent(session, FakeLiveBackend(), None, AsyncMock())
    agent._reply = AsyncMock()
    return session, agent


def test_generic_tools_execute_and_confirm_message_sends():
    async def run():
        session, agent = windows_agent()
        session.request = AsyncMock(return_value=False)  # user denies send
        session.label = AsyncMock()

        # 1. Message send click MUST ask confirmation; if denied, never clicks!
        res = await agent.tool_click(target="Send", x=950, y=950, sends_message=True)
        assert not res["ok"] and res.get("denied") is True
        session.request.assert_awaited_once()
        session.live_act.assert_not_awaited()

        # 2. Message type_text(submit=True, sends_message=True) types draft, asks confirm, skips Enter on deny!
        session.request.reset_mock()
        session.live_act = AsyncMock(return_value=['type "hello" (ok)'])
        async def push_after_type(lines):
            session.ring.push(Frame(b"typed", 800, 600, session.clock.now() + 0.01, seq=2, changed=True))
            return [lines[0] + " (ok)"]
        session.live_act.side_effect = push_after_type
        res2 = await agent.tool_type_text(text="hello", submit=True, sends_message=True)
        assert not res2["ok"] and res2.get("denied") is True and res2.get("draft_typed") is True
        session.live_act.assert_awaited_once_with(['type "hello"'])
        session.request.assert_awaited_once()

        # 3. Generic click(x, y) executes and pushes fresh screen state!
        session.live_act.reset_mock()
        async def push_after_click(lines):
            session.ring.push(Frame(b"clicked", 800, 600, session.clock.now() + 0.02, seq=3, changed=True))
            return [lines[0] + " (ok)"]
        session.live_act.side_effect = push_after_click
        res3 = await agent.tool_click(target="Search", x=500, y=200)
        assert res3["ok"] and res3["frame_seq"] == 3 and res3["screen_changed"] is True
        session.live_act.assert_awaited_once_with(["click 400 120"])

        # 4. Generic scroll tool executes cleanly at normalized coordinates
        session.live_act.reset_mock()
        async def push_after_scroll(lines):
            session.ring.push(Frame(b"scrolled", 800, 600, session.clock.now() + 0.03, seq=4, changed=True))
            return [lines[0] + " (ok)"]
        session.live_act.side_effect = push_after_scroll
        res4 = await agent.tool_scroll(direction="down", amount=2, x=500, y=500)
        assert res4["ok"] and res4["frame_seq"] == 4
        session.live_act.assert_awaited_once_with(["scroll 400 300 0 240"])
    asyncio.run(run())


def test_stale_frame_does_not_confirm_or_continue_action():
    async def run():
        session, agent = windows_agent()
        session.ring.wait_for = AsyncMock(return_value=None)
        session.live_act.return_value = ['open "Chrome" (ok)']
        outcome = await agent.tool_act(['open "Chrome"', 'type "wrong window"'])
        assert not outcome["ok"] and "unconfirmed" in outcome["error"]
        session.live_act.assert_awaited_once_with(['open "Chrome"'])
        assert not (await agent.tool_check())["ok"]
        session.ring.push(Frame(b"private", 800, 600, session.clock.now()))
        session.frames_held = "private"
        agent.last_act_t = None
        assert not (await agent.tool_check())["ok"]
        agent.decider.decide.assert_not_awaited()
    asyncio.run(run())


def test_interrupted_live_batch_stops_before_second_line():
    async def run():
        session, agent = windows_agent()
        session.auto_scrolling = True
        first = asyncio.Event()
        async def post(lines):
            first.set()
            return ["press tab (ok)"]
        session.live_act.side_effect = post
        await agent._on_event(LiveEvent("tool_call", name="act", call_id="a",
                                       args={"lines": ["press tab", "press enter"]}))
        await asyncio.wait_for(first.wait(), timeout=1)
        await agent._on_event(LiveEvent("interrupted"))
        await asyncio.gather(*agent.tasks, return_exceptions=True)
        assert not session.auto_scrolling
        session.live_act.assert_awaited_once_with(["press tab"])
        assert not session.acting
    asyncio.run(run())


def test_flare_stop_is_a_whole_command():
    assert is_stop("Flare, bas!")
    assert is_stop("stop please Flare")
    assert not is_stop("search for Flare stop")


def test_fuzzy_ocr_and_voice_turn_reset():
    async def run():
        session, agent = windows_agent()
        cands = [{"role": "text", "title": "Ahsan", "x": 120, "y": 360, "w": 80, "h": 24}]
        m = match_ax("Ehsan chat", cands)
        assert m and m[0]["title"] == "Ahsan"

        # New voice activity resets direct_handled so consecutive commands never drop
        agent.direct_handled = True
        agent.handled_actions.add("old")
        await agent._on_event(LiveEvent("activity", active=True))
        assert not agent.direct_handled and not agent.handled_actions
    asyncio.run(run())


def test_duplicate_tool_string_and_array_are_one_action():
    async def run():
        session, agent = windows_agent()
        agent.tool_act = AsyncMock(return_value={"ok": True})
        for lines in ['type "hello"\npress enter', ['type "hello"', 'press enter ']]:
            await agent._tool(LiveEvent("tool_call", name="act", args={"lines": lines}), "type and submit")
        agent.tool_act.assert_awaited_once()
    asyncio.run(run())


def test_reliability_scenarios_minimize_scroll_focus_memory_and_stop():
    from io import BytesIO
    from PIL import Image, ImageDraw

    def jpeg_bytes(draw_box=False):
        im = Image.new("RGB", (320, 200), (240, 240, 245))
        if draw_box:
            ImageDraw.Draw(im).rectangle([40, 40, 200, 140], fill=(30, 120, 220))
        buf = BytesIO()
        im.save(buf, "JPEG", quality=75)
        return buf.getvalue()

    async def run():
        session, agent = windows_agent()
        f0 = jpeg_bytes(False)
        f1 = jpeg_bytes(True)
        session.ring.push(Frame(f0, 800, 600, 0.0, seq=1, changed=True))

        # 1. Minimize uses generic OS window:minimize directive (never Win+Down!)
        async def push_changed(lines):
            session.ring.push(Frame(f1, 800, 600, session.clock.now() + 0.01, seq=session.ring.seq + 1, changed=True))
            return [lines[0] + " (ok)"]
        session.live_act.side_effect = push_changed
        r_min = await agent.tool_manage_window(action="minimize", target="Notepad")
        assert r_min["ok"] and r_min["screen_changed"] is True
        session.live_act.assert_awaited_with(['open "__win_minimize__ Notepad"'])

        # 2. Controlled scroll clamps excessive amount & interim "stop" halts auto_scrolling immediately!
        session.live_act.reset_mock()
        r_scr = await agent.tool_scroll(direction="down", amount=99, x=500, y=500)
        assert r_scr["ok"]
        session.live_act.assert_awaited_with(["scroll 400 300 0 960"])  # clamped to max 8 notches (8*120)

        session.auto_scrolling = True
        session.stop_auto_scroll = AsyncMock()
        await agent._on_event(LiveEvent("transcript_in", text="stop", final=False))
        session.stop_auto_scroll.assert_awaited_once()

        # 3. Mouse-first focus-before-typing: type_text with target+(x,y) visibly clicks BEFORE typing!
        session.live_act.reset_mock()
        posted = []
        async def record_lines(lines):
            posted.extend(lines)
            session.ring.push(Frame(f1, 800, 600, session.clock.now() + 0.02, seq=session.ring.seq + 1, changed=True))
            return [lines[0] + " (ok)"]
        session.live_act.side_effect = record_lines
        r_type = await agent.tool_type_text(text="gold price", target="Search", x=500, y=200, submit=True)
        assert r_type["ok"] and r_type.get("focused_target") == "Search"
        assert posted == ["click 400 120", 'type "gold price"', "press enter"], posted

        # 4. Anti-repeat guard on generic tools + unchanged-screen recovery hint!
        await agent._on_event(LiveEvent("activity", active=True))
        session.ring.push(Frame(f0, 800, 600, session.clock.now() + 0.03, seq=session.ring.seq + 1, changed=False))
        async def push_identical(lines):
            session.ring.push(Frame(f0, 800, 600, session.clock.now() + 0.04, seq=session.ring.seq + 1, changed=False))
            return [lines[0] + " (ok)"]
        session.live_act.side_effect = push_identical
        await agent._tool(LiveEvent("tool_call", name="click", call_id="c1", args={"target": "Btn", "x": 100, "y": 100}))
        first_reply = agent._reply.await_args.args[-1]
        assert first_reply["screen_changed"] is False
        # Exact same click in the same turn is suppressed instead of repeating!
        await agent._tool(LiveEvent("tool_call", name="click", call_id="c2", args={"target": "Btn", "x": 100, "y": 100}))
        dup_reply = agent._reply.await_args.args[-1]
        assert dup_reply.get("duplicate_suppressed") is True and dup_reply.get("recent_steps")
        # Second distinct unchanged click triggers recovery_hint!
        await agent._tool(LiveEvent("tool_call", name="click", call_id="c3", args={"target": "Btn2", "x": 120, "y": 100}))
        rec_reply = agent._reply.await_args.args[-1]
        assert "recovery_hint" in rec_reply

    asyncio.run(run())


def test_regression_window_close_spotify_maximize_whatsapp_tabs_chat_and_privacy():
    from io import BytesIO
    from PIL import Image, ImageDraw
    from freefall.live.resolve import Resolver

    def make_jpeg(color=(240, 240, 245), box=False):
        im = Image.new("RGB", (320, 200), color)
        if box:
            ImageDraw.Draw(im).rectangle([20, 20, 260, 160], fill=(40, 130, 220))
        buf = BytesIO()
        im.save(buf, "JPEG", quality=75)
        return buf.getvalue()

    async def run():
        session, agent = windows_agent()
        f0 = make_jpeg()
        f1 = make_jpeg(box=True)
        f2 = make_jpeg(color=(35, 45, 65), box=True)
        frames = [f1, f2, f0, f1, f2]
        session.ring.push(Frame(f0, 1920, 1080, 0.0, seq=1, changed=True))

        async def ok_changed(lines):
            nxt = frames.pop(0) if frames else f2
            session.ring.push(Frame(nxt, 1920, 1080, session.clock.now() + 0.01, seq=session.ring.seq + 1, changed=True))
            return [lines[0] + " (ok)"]
        session.live_act.side_effect = ok_changed

        # 1. Exact Spotify close & WhatsApp maximize directives
        r_close = await agent.tool_manage_window(action="close", target="Spotify")
        assert r_close["ok"] and r_close["screen_changed"] is True
        session.live_act.assert_awaited_with(['open "__win_close__ Spotify"'])

        r_max = await agent.tool_manage_window(action="maximize", target="WhatsApp")
        assert r_max["ok"] and r_max["screen_changed"] is True
        session.live_act.assert_awaited_with(['open "__win_maximize__ WhatsApp"'])

        # 2. Chrome tab open / switch / close without permission prompts
        for tab_act in ("new", "next", "close"):
            r_tab = await agent.tool_manage_tab(action=tab_act)
            assert r_tab["ok"]
            session.live_act.assert_awaited_with([f'open "__tab_{tab_act}__"'])

        # 3. ZiDi RaJPuT chat: hint_px selects sidebar row (y=520), NEVER top chat header (y=55)!
        cands = [
            {"role": "text", "title": "ZiDi RaJPuT", "x": 520, "y": 40, "w": 160, "h": 30},   # top chat header (opens contact info!)
            {"role": "text", "title": "ZiDi RaJPuT", "x": 90, "y": 505, "w": 150, "h": 30},   # left sidebar chat row
            {"role": "text", "title": "New Home", "x": 60, "y": 180, "w": 120, "h": 28},      # YouTube Home sidebar
        ]
        m_chat = match_ax("ZiDi RaJPuT", cands, hint_px=(160, 520), frame_size=(1920, 1080))
        assert m_chat and m_chat[0]["y"] == 505, m_chat

        # 4. "New tab" at top tab bar (1200, 18) NEVER false-snaps to far-away YouTube "New Home" (60, 180)!
        m_tab = match_ax("New tab", cands, hint_px=(1200, 18), frame_size=(1920, 1080))
        assert m_tab is None, m_tab

        # Full resolver fallback uses visual (1200, 18) cleanly when OCR rejects far-away false snap!
        async def fake_ax():
            return cands
        agent.resolver = Resolver(fake_ax, None, session.ring.newest, ring=session.ring)
        found_tab, err_tab = await agent._resolve_point("New tab", x=625, y=17)
        assert err_tab is None and found_tab and found_tab.via == "vision-xy" and abs(found_tab.x - 1200) <= 2

        # 5. Privacy hygiene: typed secret/message text is redacted in agent.trace and metrics.tool_calls!
        await agent._on_event(LiveEvent("activity", active=True))
        await agent._tool(LiveEvent("tool_call", name="type_text", call_id="p1", args={"text": "super-secret-msg"}))
        assert "super-secret-msg" not in str(agent.trace)
        assert "super-secret-msg" not in str(agent.metrics.tool_calls)

    asyncio.run(run())


def test_video_audio_interference_and_skip_disambiguation():
    import array
    import math
    from io import BytesIO
    from PIL import Image, ImageDraw
    from freefall.audio.utterance import is_ambiguous_skip
    from freefall.live.agent import SKIP_CLARIFY_TEXT
    from freefall.live.resolve import Resolver

    def make_scene(bg=(20, 25, 35), rect=(220, 180, 60)):
        im = Image.new("RGB", (320, 200), bg)
        ImageDraw.Draw(im).rectangle([20, 20, 290, 175], fill=rect)
        buf = BytesIO()
        im.save(buf, "JPEG", quality=75)
        return buf.getvalue()

    def sine_pcm(amp: float, n_samples: int = 2400) -> bytes:
        vals = [max(-32767, min(32767, int(amp * 32767 * math.sin(2 * math.pi * 440 * i / 24000)))) for i in range(n_samples)]
        return array.array("h", vals).tobytes()

    # 1. Intent classification: distinguish bare ambiguous "skip" vs explicit seek / next / skip ad
    for bare in ("skip", "skip it", "skip karo", "skip kr", "hey flare skip", "please skip!"):
        assert is_ambiguous_skip(bare), bare
    for explicit in ("skip ad", "skip ads", "skip forward 10 seconds", "skip ahead", "next video", "skip to next"):
        assert not is_ambiguous_skip(explicit), explicit

    async def run():
        # 2. Adaptive mic floor: continuous speaker playback (~0.06 RMS) adapts floor so it stops
        # pinning voice activity, while genuine user voice (~0.35 RMS) still triggers immediately!
        session, agent = windows_agent()
        bg_pcm = sine_pcm(0.08)
        voice_pcm = sine_pcm(0.45)
        for _ in range(30):
            agent._update_voice_activity(bg_pcm)
        assert agent._update_voice_activity(bg_pcm) is False
        assert agent._update_voice_activity(voice_pcm) is True

        # 3. Bare voice "skip" with NO Skip Ad button visible -> refuses guessed click & clarifies via say!
        f_vid1 = make_scene(bg=(15, 20, 30), rect=(40, 120, 220))
        f_vid2 = make_scene(bg=(230, 225, 210), rect=(240, 80, 50))  # bright scene change (video motion)
        session.ring.push(Frame(f_vid1, 1920, 1080, 1.0, seq=2, changed=True))
        cands = [{"role": "text", "title": "YouTube", "x": 40, "y": 20, "w": 110, "h": 28}]
        async def ax_cands():
            return list(cands)
        agent.resolver = Resolver(ax_cands, None, session.ring.newest, ring=session.ring)
        await agent._on_event(LiveEvent("activity", active=True))
        await agent._on_event(LiveEvent("transcript_in", text="skip", final=True))
        await agent._tool(LiveEvent("tool_call", name="click", call_id="sk1", args={"x": 820, "y": 960}))
        reply = agent._reply.await_args.args[-1]
        assert not reply["ok"] and reply.get("needs_clarification") is True
        session.live_act.assert_not_awaited()
        say_calls = [c for c in session.emit.await_args_list if c.args and c.args[0] == "say"]
        assert say_calls and say_calls[-1].kwargs.get("text") == SKIP_CLARIFY_TEXT

        # 4. Playing video pixel churn CANNOT mask a missed Skip Ad click: target_still_present=True!
        cands.append({"role": "button", "title": "Skip Ad", "x": 1560, "y": 820, "w": 120, "h": 44})
        agent.resolver.invalidate_cache()
        async def video_churn_but_button_stays(lines):
            # Video frame changes dramatically (dark -> bright), simulating active playback,
            # while the Skip Ad button is STILL at (1560, 820)!
            session.ring.push(Frame(f_vid2, 1920, 1080, session.clock.now() + 0.02, seq=session.ring.seq + 1, changed=True))
            return [lines[0] + " (ok)"]
        session.live_act.side_effect = video_churn_but_button_stays
        r_miss = await agent.tool_click(target="Skip Ad", x=840, y=780)
        assert r_miss["ok"] and r_miss["screen_changed"] is True
        assert r_miss["target_still_present"] is True and r_miss["verified"] is False

        # 5. When Skip Ad click genuinely removes the button -> target_still_present=False, verified=True!
        async def click_removes_skip_button(lines):
            cands[:] = [c for c in cands if c["title"] != "Skip Ad"]
            session.ring.push(Frame(f_vid1, 1920, 1080, session.clock.now() + 0.03, seq=session.ring.seq + 1, changed=True))
            return [lines[0] + " (ok)"]
        session.live_act.side_effect = click_removes_skip_button
        r_hit = await agent.tool_click(target="Skip Ad", x=840, y=780)
        assert r_hit["ok"] and r_hit["target_still_present"] is False and r_hit["verified"] is True

        # 6. Next video key press verifies real window_title_changed!
        session.state["frontmost_app"] = "Video One - YouTube - Google Chrome"
        async def next_video_changes_title(lines):
            session.state["frontmost_app"] = "Video Two - YouTube - Google Chrome"
            session.ring.push(Frame(f_vid2, 1920, 1080, session.clock.now() + 0.04, seq=session.ring.seq + 1, changed=True))
            return [lines[0] + " (ok)"]
        session.live_act.side_effect = next_video_changes_title
        r_next = await agent.tool_press_key(key="shift+n")
        assert r_next["ok"] and r_next.get("window_title_changed") is True

        # 7. Typed bare "skip" via Session.start also clarifies instead of guessing when no Skip Ad exists!
        s_typed = Session(Config())
        s_typed.emit = AsyncMock()
        s_typed.label = AsyncMock()
        s_typed.ax_query = AsyncMock(return_value=[{"role": "text", "title": "YouTube", "x": 10, "y": 10, "w": 90, "h": 24}])
        out = await s_typed.start("skip", user=True)
        assert out is None
        s_typed.emit.assert_any_await("say", text=SKIP_CLARIFY_TEXT)

    asyncio.run(run())


def test_slow_network_readiness_stability_focus_and_cancellation():
    import time
    from io import BytesIO
    from PIL import Image, ImageDraw
    from freefall.live.resolve import Resolver

    def blank_jpeg():
        im = Image.new("RGB", (320, 200), (255, 255, 255))
        buf = BytesIO()
        im.save(buf, "JPEG", quality=75)
        return buf.getvalue()

    def loaded_jpeg():
        im = Image.new("RGB", (320, 200), (248, 248, 252))
        d = ImageDraw.Draw(im)
        d.rectangle([16, 16, 304, 48], fill=(32, 36, 48))
        d.rectangle([28, 70, 280, 165], fill=(24, 118, 210))
        buf = BytesIO()
        im.save(buf, "JPEG", quality=75)
        return buf.getvalue()

    async def run():
        f_blank = blank_jpeg()
        f_loaded = loaded_jpeg()

        # 1. Fast path on ready page: 0 ms waiting overhead!
        session, agent = windows_agent()
        agent.ready_wait_s = 0.6
        agent.stability_settle_s = 0.04
        session.state["frontmost_app"] = "Google Chrome"
        session.ring.push(Frame(f_loaded, 1280, 720, session.clock.now(), seq=2, changed=True))
        cands = [
            {"role": "button", "title": "Search", "x": 420, "y": 110, "w": 180, "h": 40},
            {"role": "text", "title": "Home", "x": 40, "y": 110, "w": 80, "h": 30},
        ]
        async def ax_ready():
            return list(cands)
        agent.resolver = Resolver(ax_ready, None, session.ring.newest, ring=session.ring)
        async def ok_click(lines):
            session.ring.push(Frame(f_loaded, 1280, 720, session.clock.now() + 0.01, seq=session.ring.seq + 1, changed=True))
            return [lines[0] + " (ok)"]
        session.live_act.side_effect = ok_click
        t0 = time.perf_counter()
        r_fast = await agent.tool_click(target="Search", x=500, y=500)
        fast_ms = (time.perf_counter() - t0) * 1000
        assert r_fast["ok"] and r_fast["via"] == "ax" and "waited_ms" not in r_fast
        assert fast_ms < 250, f"fast path unexpectedly slow: {fast_ms:.1f} ms"
        session.live_act.assert_awaited_with(["click 510 130"])

        # 2. Delayed loading + layout shift: starts blank -> renders shifting -> settles -> clicks FINAL coords!
        session2, agent2 = windows_agent()
        agent2.ready_wait_s = 1.2
        agent2.stability_settle_s = 0.05
        session2.state["frontmost_app"] = "Google Chrome"
        session2.ring.push(Frame(f_blank, 1280, 720, session2.clock.now(), seq=2, changed=True))
        delayed_cands: list[dict] = []
        async def ax_delayed():
            return list(delayed_cands)
        agent2.resolver = Resolver(ax_delayed, None, session2.ring.newest, ring=session2.ring)
        async def ok_click2(lines):
            session2.ring.push(Frame(f_loaded, 1280, 720, session2.clock.now() + 0.01, seq=session2.ring.seq + 1, changed=True))
            return [lines[0] + " (ok)"]
        session2.live_act.side_effect = ok_click2

        async def simulate_slow_load():
            await asyncio.sleep(0.08)
            # First partial layout (Search at y=100)
            delayed_cands[:] = [{"role": "button", "title": "Search", "x": 300, "y": 80, "w": 160, "h": 40}]
            session2.ring.push(Frame(f_loaded, 1280, 720, session2.clock.now() + 0.08, seq=3, changed=True))
            await asyncio.sleep(0.03)
            # Layout shift while banner loads (Search moves down to y=240 and settles!)
            delayed_cands[:] = [{"role": "button", "title": "Search", "x": 300, "y": 220, "w": 160, "h": 40}]
            session2.ring.push(Frame(f_loaded, 1280, 720, session2.clock.now() + 0.11, seq=4, changed=True))
            await asyncio.sleep(0.03)
            session2.ring.push(Frame(f_loaded, 1280, 720, session2.clock.now() + 0.14, seq=5, changed=True))

        loader = asyncio.create_task(simulate_slow_load())
        r_slow = await agent2.tool_click(target="Search", x=500, y=500)
        await loader
        assert r_slow["ok"] and r_slow["via"] == "ax" and r_slow.get("stabilized") is True
        # Must click the SETTLED shifted center (380, 240), NOT guessed (640, 360) and NOT unshifted (380, 100)!
        session2.live_act.assert_awaited_once_with(["click 380 240"])
        wait_labels = [c for c in session2.emit.await_args_list if c.args and c.args[0] == "computer.label.updated" and c.kwargs.get("label") == "Waiting"]
        assert wait_labels, "expected clear Waiting status feedback during slow load"

        # 3. Timeout on permanently blank/slow page -> refuses to click guessed coordinates!
        session3, agent3 = windows_agent()
        agent3.ready_wait_s = 0.25
        agent3.stability_settle_s = 0.03
        session3.state["frontmost_app"] = "Google Chrome"
        session3.ring.push(Frame(f_blank, 1280, 720, session3.clock.now(), seq=2, changed=True))
        async def ax_empty():
            return []
        agent3.resolver = Resolver(ax_empty, None, session3.ring.newest, ring=session3.ring)
        r_to = await agent3.tool_click(target="Search", x=500, y=500)
        assert not r_to["ok"] and r_to.get("timed_out") is True and r_to.get("waiting_reason") == "page_not_ready"
        session3.live_act.assert_not_awaited()

        # 4. Unexpected foreground focus change mid-wait -> pauses cleanly without clicking wrong window!
        session4, agent4 = windows_agent()
        agent4.ready_wait_s = 0.8
        agent4.stability_settle_s = 0.03
        session4.state["frontmost_app"] = "Google Chrome"
        session4.ring.push(Frame(f_blank, 1280, 720, session4.clock.now(), seq=2, changed=True))
        agent4.resolver = Resolver(ax_empty, None, session4.ring.newest, ring=session4.ring)

        async def steal_focus():
            await asyncio.sleep(0.06)
            session4.state["frontmost_app"] = "Notepad"
            session4.ring.push(Frame(f_loaded, 1280, 720, session4.clock.now() + 0.06, seq=3, changed=True))

        thief = asyncio.create_task(steal_focus())
        r_focus = await agent4.tool_type_text(text="hello", target="Search", x=500, y=500)
        await thief
        assert not r_focus["ok"] and r_focus.get("focus_changed") is True
        assert r_focus.get("active_window") == "Notepad"
        session4.live_act.assert_not_awaited()

        # 5. Mid-wait cancellation on user interruption -> aborts immediately without clicking!
        session5, agent5 = windows_agent()
        agent5.ready_wait_s = 2.0
        session5.state["frontmost_app"] = "Google Chrome"
        session5.ring.push(Frame(f_blank, 1280, 720, session5.clock.now(), seq=2, changed=True))
        agent5.resolver = Resolver(ax_empty, None, session5.ring.newest, ring=session5.ring)
        await agent5._on_event(LiveEvent("tool_call", name="click", call_id="w1", args={"target": "Search", "x": 500, "y": 500}))
        await asyncio.sleep(0.08)
        await agent5._on_event(LiveEvent("interrupted"))
        await asyncio.gather(*agent5.tasks, return_exceptions=True)
        session5.live_act.assert_not_awaited()

        # 6. Stale frame protection -> refuses to click outdated coordinates when no fresh frame arrives!
        session6, agent6 = windows_agent()
        agent6.ready_wait_s = 0.2
        session6.clock.now = lambda: 100.0
        session6.ring.push(Frame(f_loaded, 1280, 720, 90.0, seq=2, changed=True))  # 10s stale (> MAX_FRAME_AGE_S)
        agent6.resolver = Resolver(ax_ready, None, session6.ring.newest, ring=session6.ring)
        r_stale = await agent6.tool_click(target="Search", x=500, y=500)
        assert not r_stale["ok"] and r_stale.get("waiting_reason") == "stale_frame"
        session6.live_act.assert_not_awaited()

    asyncio.run(run())


def test_conversational_context_existing_window_and_targeted_tab_safety():
    from io import BytesIO
    from PIL import Image, ImageDraw
    from freefall.live.context import (
        ConversationContext,
        extract_tab_title,
        is_followup_correction,
        title_suggests_unsaved,
    )
    from freefall.live.resolve import Resolver

    def scene(color=(30, 40, 58)):
        im = Image.new("RGB", (320, 200), color)
        ImageDraw.Draw(im).rectangle([20, 20, 290, 175], fill=(220, 225, 235))
        b = BytesIO()
        im.save(b, "JPEG", quality=75)
        return b.getvalue()

    # Pure unit checks for generalized window/tab/correction/unsaved helpers
    assert extract_tab_title("Pull Request #42 - Mozilla Firefox") == "Pull Request #42"
    assert extract_tab_title("Quarterly Metrics - Microsoft Edge") == "Quarterly Metrics"
    assert is_followup_correction("no, use the Chrome window already open")
    assert is_followup_correction("actually close the previous tab")
    assert not is_followup_correction("open a new tab")
    assert title_suggests_unsaved("*Untitled - Notepad")
    assert title_suggests_unsaved("● draft.md - Visual Studio Code")
    assert title_suggests_unsaved("• Unsaved Proposal - Google Chrome")
    assert not title_suggests_unsaved("Documentation - Google Chrome")

    async def run():
        session, agent = windows_agent()
        f_a, f_b, f_c = scene((25, 35, 50)), scene((60, 45, 70)), scene((30, 70, 55))
        session.ring.push(Frame(f_a, 1920, 1080, 1.0, seq=2, changed=True))
        session.state["frontmost_app"] = "Notes - Notepad"

        # 1. Focus an ALREADY-OPEN Chrome window cleanly (no profile chooser!) and observe context
        async def focus_chrome(lines):
            if lines == ['open "__win_focus__ Chrome"']:
                session.state["frontmost_app"] = "Design Spec - Google Chrome"
                session.ring.push(Frame(f_b, 1920, 1080, session.clock.now() + 0.01, seq=session.ring.seq + 1, changed=True))
            return [lines[0] + " (ok)"]

        session.live_act.side_effect = focus_chrome
        r_focus = await agent.tool_manage_window(action="focus", target="Chrome")
        assert r_focus["ok"] and r_focus["active_window"] == "Design Spec - Google Chrome"
        assert agent.ctx.previous_window == "Notes - Notepad"
        assert agent.ctx.current_tab == "Design Spec"

        # 2. Open a new tab -> tracked in opened_tabs; switch to another tab -> "previous" resolves cleanly!
        async def open_new_tab(lines):
            if lines == ['open "__tab_new__"']:
                session.state["frontmost_app"] = "New Tab - Google Chrome"
                session.ring.push(Frame(f_c, 1920, 1080, session.clock.now() + 0.02, seq=session.ring.seq + 1, changed=True))
            return [lines[0] + " (ok)"]

        session.live_act.side_effect = open_new_tab
        r_new = await agent.tool_manage_tab(action="new")
        assert r_new["ok"] and "New Tab" in agent.ctx.opened_tabs

        # Simulate visiting a third tab (generalized: "Pull Request #42")
        session.state["frontmost_app"] = "Pull Request #42 - Google Chrome"
        agent.ctx.observe_window("Pull Request #42 - Google Chrome")
        assert agent.ctx.previous_tab == "New Tab"

        # 3. Close the previous new tab via visible top tab-strip click + title verification!
        strip_tabs = [
            {"role": "tab", "title": "Design Spec", "x": 40, "y": 10, "w": 160, "h": 32},
            {"role": "tab", "title": "New Tab", "x": 210, "y": 10, "w": 160, "h": 32},
            {"role": "tab", "title": "Pull Request #42", "x": 380, "y": 10, "w": 180, "h": 32},
        ]
        async def ax_tabs():
            return list(strip_tabs)
        agent.resolver = Resolver(ax_tabs, None, session.ring.newest, ring=session.ring)

        acted_lines = []
        async def handle_tab_ops(lines):
            acted_lines.extend(lines)
            if lines == ["click 290 26"]:
                session.state["frontmost_app"] = "New Tab - Google Chrome"
                session.ring.push(Frame(f_a, 1920, 1080, session.clock.now() + 0.03, seq=session.ring.seq + 1, changed=True))
            elif lines == ['open "__tab_close__"']:
                session.state["frontmost_app"] = "Pull Request #42 - Google Chrome"
                session.ring.push(Frame(f_b, 1920, 1080, session.clock.now() + 0.04, seq=session.ring.seq + 1, changed=True))
            return [lines[0] + " (ok)"]

        session.live_act.side_effect = handle_tab_ops
        r_close_prev = await agent.tool_manage_tab(action="close", target="previous")
        assert r_close_prev["ok"] and r_close_prev["verified"] is True
        assert r_close_prev["closed_tab"] == "New Tab"
        assert acted_lines == ["click 290 26", 'open "__tab_close__"']
        assert "New Tab" not in agent.ctx.opened_tabs

        # 4. Refuse to close an unrelated tab when requested tab does not exist!
        session.live_act.reset_mock()
        async def cycle_no_match(lines):
            # Cycles between existing two tabs, never matching "Billing Portal"
            cur = session.state["frontmost_app"]
            session.state["frontmost_app"] = (
                "Design Spec - Google Chrome"
                if cur == "Pull Request #42 - Google Chrome"
                else "Pull Request #42 - Google Chrome"
            )
            session.ring.push(Frame(f_c, 1920, 1080, session.clock.now() + 0.05, seq=session.ring.seq + 1, changed=True))
            return [lines[0] + " (ok)"]

        session.live_act.side_effect = cycle_no_match
        r_missing = await agent.tool_manage_tab(action="close", target="Billing Portal")
        assert not r_missing["ok"] and r_missing.get("target_not_found") is True
        # Ensure __tab_close__ was NEVER called!
        sent = [c.args[0][0] for c in session.live_act.await_args_list]
        assert 'open "__tab_close__"' not in sent

        # 5. Ambiguous multiple matching tabs -> ask briefly via say instead of guessing!
        strip_tabs[:] = [
            {"role": "tab", "title": "Project Plan", "x": 40, "y": 10, "w": 160, "h": 32},
            {"role": "tab", "title": "Project Budget", "x": 210, "y": 10, "w": 160, "h": 32},
        ]
        agent.resolver.invalidate_cache()
        session.live_act.reset_mock()
        r_ambig = await agent.tool_manage_tab(action="close", target="Project")
        assert not r_ambig["ok"] and r_ambig.get("needs_clarification") is True
        assert len(r_ambig.get("matches", [])) == 2
        session.live_act.assert_not_awaited()

        # 6. Ambiguous "previous" tab when no prior tab has been observed -> asks instead of guessing!
        s_fresh, a_fresh = windows_agent()
        s_fresh.state["frontmost_app"] = "Home - Microsoft Edge"
        r_unk = await a_fresh.tool_manage_tab(action="close", target="previous")
        assert not r_unk["ok"] and r_unk.get("needs_clarification") is True
        s_fresh.live_act.assert_not_awaited()

        # 7. Unsaved-work protection on BOTH windows and tabs -> requires confirmation!
        session.request = AsyncMock(return_value=False)
        session.label = AsyncMock()
        session.live_act.reset_mock()
        r_unsaved_win = await agent.tool_manage_window(action="close", target="*Untitled - Notepad")
        assert not r_unsaved_win["ok"] and r_unsaved_win.get("unsaved_protected") is True
        session.live_act.assert_not_awaited()

        session.state["frontmost_app"] = "• Unsaved Draft - Google Chrome"
        r_unsaved_tab = await agent.tool_manage_tab(action="close")
        assert not r_unsaved_tab["ok"] and r_unsaved_tab.get("unsaved_protected") is True
        session.live_act.assert_not_awaited()

    asyncio.run(run())


def test_overlay_answer_boxes_update_dismiss_safety_and_responsiveness():
    from freefall.live.resolve import Resolver

    async def run():
        session, agent = windows_agent()
        session.state["frontmost_app"] = "Dashboard - Google Chrome"
        session.ring.push(Frame(b"frame", 1920, 1080, 1.0, seq=2, changed=True))
        cands = [
            {"role": "text", "title": "Revenue Chart", "x": 220, "y": 280, "w": 200, "h": 34},
            {"role": "text", "title": "Error Rate", "x": 1120, "y": 310, "w": 160, "h": 34},
        ]
        async def ax_c():
            return cands
        agent.resolver = Resolver(ax_c, None, session.ring.newest, ring=session.ring)

        # 1. Show two concurrent readable answer boxes via existing ink.draw overlay (NEVER types into apps!)
        r1 = await agent.tool_show_note(
            id="rev",
            title="Revenue Trend",
            text="- Q4 rose 18% after launch\n- Highest dip was in week 2",
            anchor_target="Revenue Chart",
        )
        r2 = await agent.tool_show_note(
            id="err",
            title="Latency Note",
            text="Spike aligns with batch export at 02:00 UTC.",
            x=680,
            y=420,
        )
        assert r1["ok"] and r2["ok"] and r2["active_note_count"] == 2
        # Anchored to real local OCR box center (320, 297), NEVER called live_act / type_text!
        assert r1["x"] == 320 and r1["y"] == 297
        session.live_act.assert_not_awaited()

        # Verify emitted ink.draw payloads use existing protocol shape="text" & kind="note"
        note_emits = [
            c.kwargs for c in session.emit.await_args_list
            if c.args and c.args[0] == "ink.draw" and c.kwargs.get("params", {}).get("kind") == "note"
        ]
        assert len(note_emits) == 2
        assert note_emits[0]["shape"] == "text" and note_emits[0]["params"]["id"] == "rev"
        assert note_emits[1]["params"]["id"] == "err"

        # 2. In-place update preserves position & does not duplicate
        r_upd = await agent.tool_show_note(
            action="update",
            id="rev",
            title="Revenue Trend (Updated)",
            text="Q4 rose 18% YoY; check [report](https://example.com/r).",
        )
        assert r_upd["ok"] and r_upd["active_note_count"] == 2 and r_upd["x"] == 320
        last_params = session.emit.await_args_list[-1].kwargs["params"]
        assert "https://example.com" not in last_params["text"] and "report" in last_params["text"]

        # 3. Credential-prompt safety check still applies to on-screen notes
        r_sec = await agent.tool_show_note(id="bad", text="Please enter your password to continue.")
        assert not r_sec["ok"]

        # 4. Dismiss single box cleanly
        r_dis = await agent.tool_show_note(action="dismiss", id="err")
        assert r_dis["ok"] and r_dis["removed"] is True and r_dis["active_note_count"] == 1

        # 5. Max-6 eviction prevents screen clutter
        for i in range(6):
            await agent.tool_show_note(id=f"extra_{i}", text=f"Point {i}", x=100 + i * 80, y=300)
        assert len(agent.ctx.active_notes) == 6
        assert "rev" not in agent.ctx.active_notes  # oldest evicted

        # 6. Remain responsive while boxes are shown; spoken Stop clears all boxes immediately!
        session.stop = AsyncMock()
        await agent._spoken_stop()
        assert len(agent.ctx.active_notes) == 0
        clear_emits = [
            c.kwargs for c in session.emit.await_args_list
            if c.args and c.args[0] == "ink.draw" and c.kwargs.get("shape") == "clear"
        ]
        assert clear_emits, "spoken stop must clear visible overlay notes"

    asyncio.run(run())




