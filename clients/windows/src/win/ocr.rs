//! Native Windows 10/11 WinRT OCR (`Windows.Media.Ocr.OcrEngine`) for ~80ms
//! local, pixel-exact text grounding across ANY app, browser page, Electron
//! sidebar (WhatsApp, Discord, VS Code), or web canvas — zero cloud API calls
//! and zero external installs!
//!
//! Strictly Full-Screen Drive mode only: Private mode never stores frames here.

use std::sync::Mutex;

use freefall_client_core::protocol::AxElement;
use windows::Graphics::Imaging::{BitmapPixelFormat, SoftwareBitmap};
use windows::Media::Ocr::OcrEngine;
use windows::Storage::Streams::DataWriter;

struct LastFrame {
    seq: u64,
    width: u32,
    height: u32,
    bgra: Vec<u8>,
}

struct OcrCache {
    seq: u64,
    frame: [u32; 2],
    elements: Vec<AxElement>,
}

static LAST_FRAME: Mutex<Option<LastFrame>> = Mutex::new(None);
static OCR_CACHE: Mutex<Option<OcrCache>> = Mutex::new(None);
static FRAME_SEQ: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(1);

/// Record the latest Full-Screen captured BGRA frame for instant on-demand OCR.
/// Never called for Private-mode captures.
pub fn record_fullscreen_bgra(width: u32, height: u32, bgra: &[u8]) {
    if width == 0 || height == 0 || bgra.len() < (width as usize) * (height as usize) * 4 {
        return;
    }
    let seq = FRAME_SEQ.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
    if let Ok(mut guard) = LAST_FRAME.lock() {
        *guard = Some(LastFrame {
            seq,
            width,
            height,
            bgra: bgra.to_vec(),
        });
    }
}

/// Clear stored full-screen pixels (e.g. on session end or Private mode).
pub fn clear() {
    if let Ok(mut g) = LAST_FRAME.lock() {
        *g = None;
    }
    if let Ok(mut g) = OCR_CACHE.lock() {
        *g = None;
    }
}

/// Run native Windows WinRT OCR on the latest Full-Screen frame (cached per
/// frame sequence so repeated lookups on the same frame take 0 ms!).
/// Returns `AxElement`s mapped into `target_frame` pixel coordinates.
pub fn recognize_latest(target_frame: [u32; 2]) -> Vec<AxElement> {
    let snapshot = {
        let Ok(guard) = LAST_FRAME.lock() else {
            return Vec::new();
        };
        let Some(f) = guard.as_ref() else {
            return Vec::new();
        };
        if let Ok(cache) = OCR_CACHE.lock()
            && let Some(c) = cache.as_ref()
            && c.seq == f.seq
            && c.frame == target_frame
        {
            return c.elements.clone();
        }
        (f.seq, f.width, f.height, f.bgra.clone())
    };

    let (seq, w, h, bgra) = snapshot;
    let elements = recognize_bgra(w, h, &bgra, target_frame).unwrap_or_default();
    if let Ok(mut cache) = OCR_CACHE.lock() {
        *cache = Some(OcrCache {
            seq,
            frame: target_frame,
            elements: elements.clone(),
        });
    }
    elements
}

fn recognize_bgra(w: u32, h: u32, bgra: &[u8], target_frame: [u32; 2]) -> Result<Vec<AxElement>, String> {
    if w == 0 || h == 0 || target_frame[0] == 0 || target_frame[1] == 0 {
        return Ok(Vec::new());
    }
    let engine = OcrEngine::TryCreateFromUserProfileLanguages()
        .map_err(|e| format!("ocr: engine unavailable: {e}"))?;

    let writer = DataWriter::new().map_err(|e| format!("ocr: writer: {e}"))?;
    writer.WriteBytes(bgra).map_err(|e| format!("ocr: write bytes: {e}"))?;
    let ibuf = writer.DetachBuffer().map_err(|e| format!("ocr: detach buffer: {e}"))?;

    let bmp = SoftwareBitmap::CreateCopyFromBuffer(&ibuf, BitmapPixelFormat::Bgra8, w as i32, h as i32)
        .map_err(|e| format!("ocr: software bitmap: {e}"))?;

    let res = engine
        .RecognizeAsync(&bmp)
        .map_err(|e| format!("ocr: recognize async: {e}"))?
        .join()
        .map_err(|e| format!("ocr: recognize join: {e}"))?;

    let lines = res.Lines().map_err(|e| format!("ocr: lines: {e}"))?;
    let sx = (target_frame[0] as f64) / (w as f64);
    let sy = (target_frame[1] as f64) / (h as f64);

    let mut out = Vec::new();
    let line_count = lines.Size().unwrap_or(0);
    for li in 0..line_count {
        let Ok(line) = lines.GetAt(li) else {
            continue;
        };
        let Ok(words) = line.Words() else {
            continue;
        };
        let word_count = words.Size().unwrap_or(0);
        if word_count == 0 {
            continue;
        }

        // Compute tight bounding box of the whole line AND emit individual
        // meaningful words so both multi-word ("Ask Google", "New Tab") and
        // single-word ("Bilal", "Send", "Compose") targets match cleanly!
        let mut min_x = f64::INFINITY;
        let mut min_y = f64::INFINITY;
        let mut max_x = f64::NEG_INFINITY;
        let mut max_y = f64::NEG_INFINITY;

        for wi in 0..word_count {
            let Ok(word) = words.GetAt(wi) else {
                continue;
            };
            let Ok(rect) = word.BoundingRect() else {
                continue;
            };
            let wx = rect.X as f64;
            let wy = rect.Y as f64;
            let ww = rect.Width as f64;
            let wh = rect.Height as f64;
            if ww <= 1.0 || wh <= 1.0 {
                continue;
            }
            min_x = min_x.min(wx);
            min_y = min_y.min(wy);
            max_x = max_x.max(wx + ww);
            max_y = max_y.max(wy + wh);

            if word_count > 1 {
                let wtxt = word.Text().map(|s| s.to_string()).unwrap_or_default();
                let wtrim = wtxt.trim();
                if wtrim.len() >= 2 && out.len() < 320 {
                    out.push(AxElement {
                        n: None,
                        role: "text".into(),
                        title: Some(wtrim.to_string()),
                        label: None,
                        placeholder: None,
                        id: None,
                        value: None,
                        enabled: None,
                        dialog: None,
                        x: (wx * sx).round() as i64,
                        y: (wy * sy).round() as i64,
                        w: (ww * sx).round().max(1.0) as i64,
                        h: (wh * sy).round().max(1.0) as i64,
                    });
                }
            }
        }

        let line_text = line.Text().map(|s| s.to_string()).unwrap_or_default();
        let trimmed = line_text.trim();
        if !trimmed.is_empty() && min_x.is_finite() && max_x > min_x && max_y > min_y && out.len() < 350 {
            out.push(AxElement {
                n: None,
                role: "text".into(),
                title: Some(trimmed.to_string()),
                label: None,
                placeholder: None,
                id: None,
                value: None,
                enabled: None,
                dialog: None,
                x: (min_x * sx).round() as i64,
                y: (min_y * sy).round() as i64,
                w: ((max_x - min_x) * sx).round().max(1.0) as i64,
                h: ((max_y - min_y) * sy).round().max(1.0) as i64,
            });
        }
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn winrt_ocr_handles_blank_frame_cleanly_and_caches() {
        let _ = crate::win::init();
        let w = 160u32;
        let h = 80u32;
        let bgra = vec![255u8; (w * h * 4) as usize];
        record_fullscreen_bgra(w, h, &bgra);
        let r1 = recognize_latest([w, h]);
        let r2 = recognize_latest([w, h]);
        assert_eq!(r1, r2);
        clear();
        assert!(recognize_latest([w, h]).is_empty());
    }
}
