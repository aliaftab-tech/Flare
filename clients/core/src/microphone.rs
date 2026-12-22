//! Hands-free endpoint detection. Count PCM samples, not UI event arrival time.
const MS: usize = 24; // 24 kHz mono PCM

#[derive(Default)]
pub struct SpeechGate {
    floor: f32,
    onset: usize,
    elapsed: usize,
    quiet: usize,
    steady: usize,
    low: f32,
    high: f32,
    /// Tracks continuous fluctuating speaker playback (e.g. YouTube speech/music
    /// over speakers) that oscillates too much for the flat `steady` check to
    /// catch, preventing a 14-second VAD lockup while video is playing.
    band_time: usize,
    band_low: f32,
    band_high: f32,
}

#[derive(Debug, PartialEq)]
pub enum Speech {
    Waiting,
    Start,
    Speaking,
    End,
}

impl SpeechGate {
    pub fn push(&mut self, level: f32, samples: usize) -> Speech {
        if self.elapsed == 0 {
            let start = (self.floor * 1.42 + 0.015).clamp(0.06, 0.72);
            if level < start {
                self.onset = 0;
                // Asymmetric attack/release floor tracker: rises promptly toward
                // fluctuating playback peaks (250 ms) and decays smoothly (800 ms)
                // so playback dips promptly restore normal speech sensitivity.
                let tau_ms = if level > self.floor { 250 } else { 800 };
                let weight = 1.0 - (-(samples as f32) / (MS * tau_ms) as f32).exp();
                self.floor += weight * (level - self.floor);
                return Speech::Waiting;
            }
            self.onset += samples;
            if self.onset < 50 * MS {
                return Speech::Waiting;
            }
            self.elapsed = self.onset;
            self.low = level;
            self.high = level;
            self.band_low = level;
            self.band_high = level;
            self.band_time = 0;
            return Speech::Start;
        }
        self.elapsed += samples;
        self.low = self.low.min(level);
        self.high = self.high.max(level);
        // Learn a sustained playback level even when music started mid-command.
        // Speech peaks break the window and cannot immediately raise the floor.
        if self.high - self.low > 0.012 + self.low * 0.22 {
            self.low = level;
            self.high = level;
            self.steady = 0;
        }
        self.steady += samples;
        let keep = (self.floor * 1.25 + 0.008).max(0.04);
        if level < keep {
            self.quiet += samples;
            self.band_time = 0;
            self.band_low = level;
            self.band_high = level;
        } else {
            self.quiet = 0;
            // Fluctuating speaker playback (music/YouTube video) stays continuously
            // above `keep` with a bounded dynamic range and no syllable/word dips
            // below ~0.06. Adapt the floor instead of holding Speaking for 14s.
            let next_low = if self.band_time == 0 { level } else { self.band_low.min(level) };
            let next_high = if self.band_time == 0 { level } else { self.band_high.max(level) };
            if next_low >= 0.06 && (next_high - next_low) <= (0.18 + next_low * 0.65) {
                self.band_low = next_low;
                self.band_high = next_high;
                self.band_time += samples;
            } else {
                self.band_low = level;
                self.band_high = level;
                self.band_time = 0;
            }
        }
        // Moderate continuous playback (<= 0.38) adapts in 1.6s; louder continuous
        // sound takes 3.2s so loud unbroken user speech is not clipped early.
        let band_limit = if self.band_high <= 0.38 { 1_600 * MS } else { 3_200 * MS };
        let learned_steady = self.steady >= 820 * MS;
        let learned_band = self.band_time >= band_limit;
        if learned_steady || learned_band || self.quiet >= 520 * MS || self.elapsed >= 14_000 * MS {
            let floor = if learned_steady {
                self.high
            } else if learned_band {
                // Settle at the balanced band midpoint rather than pinning to the
                // loudest playback peak so modest user speech still triggers Start!
                let mid = self.band_low + (self.band_high - self.band_low) * 0.45;
                mid.max(self.floor)
            } else {
                self.floor
            };
            *self = Self { floor, ..Self::default() };
            return Speech::End;
        }
        Speech::Speaking
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn steady_playback_does_not_hold_or_retrigger_a_command() {
        for chunk_ms in [5, 10, 20, 40] {
            let mut gate = SpeechGate::default();
            let mut transitions = vec![];
            for ms in (0..5000).step_by(chunk_ms) {
                let level = if (2000..2500).contains(&ms) { 0.55 } else { 0.18 };
                let state = gate.push(level, chunk_ms * MS);
                if matches!(state, Speech::Start | Speech::End) {
                    transitions.push(state);
                }
            }
            assert_eq!(transitions, [Speech::Start, Speech::End, Speech::Start, Speech::End]);
        }
    }

    #[test]
    fn fluctuating_video_playback_adapts_floor_and_allows_skip_command() {
        // Simulate YouTube video audio over speakers oscillating 0.12..0.24 every 120 ms,
        // followed by the user saying "skip" at 0.62 for 400 ms starting at 2600 ms.
        for chunk_ms in [10, 20] {
            let mut gate = SpeechGate::default();
            let mut events = vec![];
            for ms in (0..4500).step_by(chunk_ms) {
                let video_bg = match (ms / 120) % 4 {
                    0 => 0.12,
                    1 => 0.24,
                    2 => 0.15,
                    _ => 0.21,
                };
                let level = if (2600..3000).contains(&ms) { 0.62 } else { video_bg };
                let state = gate.push(level, chunk_ms * MS);
                if matches!(state, Speech::Start | Speech::End) {
                    events.push((ms, state));
                }
            }
            // First Start/End adapts to the fluctuating playback well before 2600 ms;
            // second Start/End cleanly captures the user's brief "skip" utterance!
            assert_eq!(events.len(), 4, "chunk_ms={chunk_ms} events={events:?}");
            assert_eq!(events[0].1, Speech::Start);
            assert_eq!(events[1].1, Speech::End);
            assert!(events[1].0 < 2000, "should adapt before 2s, got {:?}", events[1]);
            assert_eq!(events[2].1, Speech::Start);
            assert!((2600..=2700).contains(&events[2].0), "user 'skip' start: {:?}", events[2]);
            assert_eq!(events[3].1, Speech::End);
            assert!(events[3].0 <= 3600, "user 'skip' should end promptly after speech: {:?}", events[3]);
        }
    }

    #[test]
    fn modest_user_voice_still_triggers_over_louder_fluctuating_media_playback() {
        // Louder fluctuating video audio (0.18..0.32) followed by modest user speech (0.45)
        // must still trigger Speech::Start and Speech::End cleanly instead of locking out the user!
        let mut gate = SpeechGate::default();
        let mut events = vec![];
        for ms in (0..4600).step_by(20) {
            let video_bg = match (ms / 120) % 4 {
                0 => 0.18,
                1 => 0.32,
                2 => 0.21,
                _ => 0.29,
            };
            let level = if (2600..3050).contains(&ms) { 0.45 } else { video_bg };
            let state = gate.push(level, 20 * MS);
            if matches!(state, Speech::Start | Speech::End) {
                events.push((ms, state));
            }
        }
        assert_eq!(events.len(), 4, "events={events:?}");
        assert_eq!(events[2].1, Speech::Start);
        assert!((2600..=2720).contains(&events[2].0), "user start={:?}", events[2]);
        assert_eq!(events[3].1, Speech::End);
    }

    #[test]
    fn short_click_is_ignored_and_a_pause_inside_speech_is_allowed() {
        let mut gate = SpeechGate::default();
        assert_eq!(gate.push(0.8, 20 * MS), Speech::Waiting);
        assert_eq!(gate.push(0.0, 100 * MS), Speech::Waiting);
        assert_eq!(gate.push(0.4, 60 * MS), Speech::Start);
        assert_eq!(gate.push(0.01, 300 * MS), Speech::Speaking);
        assert_eq!(gate.push(0.5, 200 * MS), Speech::Speaking);
        assert_eq!(gate.push(0.0, 520 * MS), Speech::End);
    }
}
