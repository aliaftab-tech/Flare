//! Real-time WASAPI audio I/O via `cpal`.
//!
//! - Capture: reads device-native sample rate & channels, mixes to mono,
//!   linearly resamples to **24 kHz PCM16 LE mono** (the brain's wire format),
//!   computes an RMS level meter for the Voice Orb, and delivers chunks over a
//!   callback.
//! - Playback: lock-safe ring buffer receiving **24 kHz PCM16 LE mono** chunks
//!   from `MediaKind::VoiceOut`, resampling to the output device's rate &
//!   channel layout on the fly. Supports instant [`AudioOutput::clear`] for
//!   user barge-in or `Esc×2`.

use std::collections::VecDeque;
use std::sync::{Arc, Mutex};

use cpal::traits::{DeviceTrait, HostTrait, StreamTrait};
use cpal::{SampleFormat, Stream, StreamConfig};

use crate::state::{AudioDeviceDto, AudioDevicesDto};

/// The Freefall wire format sample rate for both `AudioIn` and `VoiceOut`.
pub const WIRE_SAMPLE_RATE: u32 = 24_000;
/// Cap buffered playback audio (~6 seconds at 24 kHz) so runaway streams cannot grow unbounded.
const MAX_PLAYBACK_SAMPLES: usize = (WIRE_SAMPLE_RATE as usize) * 6;

pub fn list_devices() -> AudioDevicesDto {
    let host = cpal::default_host();
    let default_in = host.default_input_device().and_then(|d| d.name().ok());
    let default_out = host.default_output_device().and_then(|d| d.name().ok());

    let inputs = host
        .input_devices()
        .map(|it| {
            it.filter_map(|d| d.name().ok())
                .map(|name| AudioDeviceDto {
                    is_default: default_in.as_deref() == Some(name.as_str()),
                    name,
                })
                .collect()
        })
        .unwrap_or_default();

    let outputs = host
        .output_devices()
        .map(|it| {
            it.filter_map(|d| d.name().ok())
                .map(|name| AudioDeviceDto {
                    is_default: default_out.as_deref() == Some(name.as_str()),
                    name,
                })
                .collect()
        })
        .unwrap_or_default();

    AudioDevicesDto { inputs, outputs }
}

/// Mix multi-channel f32 samples into mono f32.
pub fn to_mono(samples: &[f32], channels: usize) -> Vec<f32> {
    if channels <= 1 {
        return samples.to_vec();
    }
    let frames = samples.len() / channels;
    let mut out = Vec::with_capacity(frames);
    let inv = 1.0 / (channels as f32);
    for frame in samples.chunks_exact(channels) {
        let sum: f32 = frame.iter().copied().sum();
        out.push(sum * inv);
    }
    out
}

/// Linearly resample mono f32 from `src_rate` to `dst_rate`.
pub fn resample_mono(input: &[f32], src_rate: u32, dst_rate: u32) -> Vec<f32> {
    if input.is_empty() || src_rate == 0 || dst_rate == 0 {
        return Vec::new();
    }
    if src_rate == dst_rate {
        return input.to_vec();
    }
    let ratio = src_rate as f64 / dst_rate as f64;
    let out_len = ((input.len() as f64) / ratio).floor() as usize;
    let mut out = Vec::with_capacity(out_len);
    for i in 0..out_len {
        let pos = i as f64 * ratio;
        let idx = pos as usize;
        let frac = (pos - idx as f64) as f32;
        let a = input[idx];
        let b = *input.get(idx + 1).unwrap_or(&a);
        out.push(a + (b - a) * frac);
    }
    out
}

/// Convert mono f32 (`[-1.0, 1.0]`) to little-endian PCM16 bytes.
pub fn f32_to_pcm16_le(samples: &[f32]) -> Vec<u8> {
    let mut bytes = Vec::with_capacity(samples.len() * 2);
    for &s in samples {
        let clamped = s.clamp(-1.0, 1.0);
        let q = (clamped * 32767.0).round() as i16;
        bytes.extend_from_slice(&q.to_le_bytes());
    }
    bytes
}

/// Compute normalized RMS level in `[0.0, 1.0]`.
pub fn rms_level(samples: &[f32]) -> f32 {
    if samples.is_empty() {
        return 0.0;
    }
    let sum_sq: f32 = samples.iter().map(|s| s * s).sum();
    let rms = (sum_sq / samples.len() as f32).sqrt();
    // Boost typical speech RMS slightly so UI meters feel responsive.
    (rms * 3.5).clamp(0.0, 1.0)
}

pub struct MicCapture {
    _stream: Stream,
}

impl MicCapture {
    /// Start capturing microphone audio until the returned [`MicCapture`] is dropped.
    pub fn start<F>(
        preferred_device: Option<&str>,
        on_pcm24k: F,
    ) -> Result<Self, String>
    where
        F: FnMut(Vec<u8>, f32) + Send + 'static,
    {
        let host = cpal::default_host();
        let device = match preferred_device {
            Some(name) => host
                .input_devices()
                .map_err(|e| format!("cannot enumerate microphones: {e}"))?
                .find(|d| d.name().ok().as_deref() == Some(name))
                .or_else(|| host.default_input_device()),
            None => host.default_input_device(),
        }
        .ok_or("no microphone device found")?;

        let supported = device
            .default_input_config()
            .map_err(|e| format!("cannot query microphone config: {e}"))?;
        let sample_rate = supported.sample_rate().0;
        let channels = supported.channels() as usize;
        let config: StreamConfig = supported.into();

        let callback = Arc::new(Mutex::new(on_pcm24k));
        let err_fn = |err| {
            let _ = err;
        };

        let emit = {
            let callback = Arc::clone(&callback);
            move |mono: &[f32]| {
                if mono.is_empty() {
                    return;
                }
                let level = rms_level(mono);
                let resampled = resample_mono(mono, sample_rate, WIRE_SAMPLE_RATE);
                let pcm = f32_to_pcm16_le(&resampled);
                if !pcm.is_empty()
                    && let Ok(mut cb) = callback.lock()
                {
                    cb(pcm, level);
                }
            }
        };

        let stream = match supported_format(&device)? {
            SampleFormat::F32 => {
                let emit = emit.clone();
                device.build_input_stream(
                    &config,
                    move |data: &[f32], _| {
                        let mono = to_mono(data, channels);
                        emit(&mono);
                    },
                    err_fn,
                    None,
                )
            }
            SampleFormat::I16 => {
                let emit = emit.clone();
                device.build_input_stream(
                    &config,
                    move |data: &[i16], _| {
                        let f32_buf: Vec<f32> = data.iter().map(|&s| s as f32 / 32768.0).collect();
                        let mono = to_mono(&f32_buf, channels);
                        emit(&mono);
                    },
                    err_fn,
                    None,
                )
            }
            SampleFormat::U16 => {
                let emit = emit.clone();
                device.build_input_stream(
                    &config,
                    move |data: &[u16], _| {
                        let f32_buf: Vec<f32> = data.iter().map(|&s| (s as f32 - 32768.0) / 32768.0).collect();
                        let mono = to_mono(&f32_buf, channels);
                        emit(&mono);
                    },
                    err_fn,
                    None,
                )
            }
            other => return Err(format!("unsupported microphone format: {other:?}")),
        }
        .map_err(|e| format!("cannot open microphone stream: {e}"))?;

        stream.play().map_err(|e| format!("cannot start microphone stream: {e}"))?;
        Ok(Self { _stream: stream })
    }
}

fn supported_format(device: &cpal::Device) -> Result<SampleFormat, String> {
    Ok(device
        .default_input_config()
        .map_err(|e| format!("cannot query microphone config: {e}"))?
        .sample_format())
}

struct PlaybackBuffer {
    queue: VecDeque<f32>,
    phase: f64,
    last: f32,
}

impl PlaybackBuffer {
    fn new() -> Self {
        Self {
            queue: VecDeque::new(),
            phase: 0.0,
            last: 0.0,
        }
    }

    fn push_pcm24k(&mut self, bytes: &[u8]) {
        for chunk in bytes.chunks_exact(2) {
            let s = i16::from_le_bytes([chunk[0], chunk[1]]) as f32 / 32768.0;
            self.queue.push_back(s);
        }
        while self.queue.len() > MAX_PLAYBACK_SAMPLES {
            self.queue.pop_front();
        }
    }

    fn next_sample(&mut self, step: f64) -> f32 {
        if self.queue.is_empty() {
            self.phase = 0.0;
            self.last *= 0.9;
            return self.last;
        }
        self.phase += step;
        while self.phase >= 1.0 {
            if let Some(s) = self.queue.pop_front() {
                self.last = s;
            }
            self.phase -= 1.0;
        }
        let next = self.queue.front().copied().unwrap_or(self.last);
        self.last + (next - self.last) * (self.phase as f32)
    }

    fn clear(&mut self) {
        self.queue.clear();
        self.phase = 0.0;
        self.last = 0.0;
    }
}

pub struct SpeakerOutput {
    buf: Arc<Mutex<PlaybackBuffer>>,
    _stream: Stream,
}

impl SpeakerOutput {
    pub fn start(preferred_device: Option<&str>) -> Result<Self, String> {
        let host = cpal::default_host();
        let device = match preferred_device {
            Some(name) => host
                .output_devices()
                .map_err(|e| format!("cannot enumerate speakers: {e}"))?
                .find(|d| d.name().ok().as_deref() == Some(name))
                .or_else(|| host.default_output_device()),
            None => host.default_output_device(),
        }
        .ok_or("no speaker output device found")?;

        let supported = device
            .default_output_config()
            .map_err(|e| format!("cannot query speaker config: {e}"))?;
        let out_rate = supported.sample_rate().0;
        let channels = supported.channels() as usize;
        let format = supported.sample_format();
        let config: StreamConfig = supported.into();
        let step = WIRE_SAMPLE_RATE as f64 / out_rate.max(1) as f64;

        let buf = Arc::new(Mutex::new(PlaybackBuffer::new()));
        let buf_cb = Arc::clone(&buf);
        let err_fn = |err| {
            let _ = err;
        };

        let stream = match format {
            SampleFormat::F32 => device.build_output_stream(
                &config,
                move |data: &mut [f32], _| {
                    let Ok(mut b) = buf_cb.lock() else {
                        data.fill(0.0);
                        return;
                    };
                    for frame in data.chunks_mut(channels) {
                        let s = b.next_sample(step);
                        frame.fill(s);
                    }
                },
                err_fn,
                None,
            ),
            SampleFormat::I16 => device.build_output_stream(
                &config,
                move |data: &mut [i16], _| {
                    let Ok(mut b) = buf_cb.lock() else {
                        data.fill(0);
                        return;
                    };
                    for frame in data.chunks_mut(channels) {
                        let s = (b.next_sample(step).clamp(-1.0, 1.0) * 32767.0).round() as i16;
                        frame.fill(s);
                    }
                },
                err_fn,
                None,
            ),
            SampleFormat::U16 => device.build_output_stream(
                &config,
                move |data: &mut [u16], _| {
                    let Ok(mut b) = buf_cb.lock() else {
                        data.fill(32768);
                        return;
                    };
                    for frame in data.chunks_mut(channels) {
                        let s = ((b.next_sample(step).clamp(-1.0, 1.0) * 32767.0) + 32768.0).round() as u16;
                        frame.fill(s);
                    }
                },
                err_fn,
                None,
            ),
            other => return Err(format!("unsupported speaker format: {other:?}")),
        }
        .map_err(|e| format!("cannot open speaker stream: {e}"))?;

        stream.play().map_err(|e| format!("cannot start speaker stream: {e}"))?;
        Ok(Self { buf, _stream: stream })
    }

    pub fn push_pcm24k(&self, bytes: &[u8]) {
        if let Ok(mut b) = self.buf.lock() {
            b.push_pcm24k(bytes);
        }
    }

    pub fn clear(&self) {
        if let Ok(mut b) = self.buf.lock() {
            b.clear();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn resample_48k_to_24k_halves_length() {
        let input: Vec<f32> = (0..480).map(|i| (i as f32 / 480.0).sin()).collect();
        let out = resample_mono(&input, 48_000, WIRE_SAMPLE_RATE);
        assert_eq!(out.len(), 240);
    }

    #[test]
    fn resample_16k_to_24k_scales_up() {
        let input: Vec<f32> = vec![0.25; 160];
        let out = resample_mono(&input, 16_000, WIRE_SAMPLE_RATE);
        assert_eq!(out.len(), 240);
        assert!((out[100] - 0.25).abs() < 1e-4);
    }

    #[test]
    fn stereo_mixes_to_mono_and_converts_pcm16() {
        let stereo = vec![0.5, -0.5, 1.0, 0.0];
        let mono = to_mono(&stereo, 2);
        assert_eq!(mono, vec![0.0, 0.5]);
        let pcm = f32_to_pcm16_le(&mono);
        assert_eq!(pcm.len(), 4);
        assert_eq!(i16::from_le_bytes([pcm[0], pcm[1]]), 0);
        assert!(i16::from_le_bytes([pcm[2], pcm[3]]) > 16000);
    }

    #[test]
    fn playback_buffer_clears_instantly() {
        let mut buf = PlaybackBuffer::new();
        buf.push_pcm24k(&f32_to_pcm16_le(&[0.5, 0.5, 0.5]));
        assert!(!buf.queue.is_empty());
        buf.clear();
        assert!(buf.queue.is_empty());
        assert_eq!(buf.next_sample(1.0), 0.0);
    }
}
