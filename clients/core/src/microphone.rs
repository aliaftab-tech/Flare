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
            let start = (self.floor * 1.65 + 0.012).clamp(0.06, 0.85);
            if level < start {
                self.onset = 0;
                let weight = 1.0 - (-(samples as f32) / (MS * 250) as f32).exp();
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
        } else {
            self.quiet = 0;
        }
        if self.steady >= 820 * MS || self.quiet >= 520 * MS || self.elapsed >= 14_000 * MS {
            let floor = if self.steady >= 820 * MS { self.high } else { self.floor };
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
