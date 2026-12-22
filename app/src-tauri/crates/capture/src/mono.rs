//! Device bytes to one channel of numbers.

/// How a device writes one sample. All are little endian.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Encoding {
    F32,
    I16,
    I24,
    /// Also 24 bits in a container of 32, because those sit in the upper bits.
    I32,
}

impl Encoding {
    fn bytes(self) -> usize {
        match self {
            Self::I16 => 2,
            Self::I24 => 3,
            Self::F32 | Self::I32 => 4,
        }
    }

    fn read(self, bytes: &[u8]) -> f32 {
        match (self, bytes) {
            (Self::F32, &[a, b, c, d]) => f32::from_le_bytes([a, b, c, d]),
            (Self::I16, &[a, b]) => f32::from(i16::from_le_bytes([a, b])) / 32768.0,
            (Self::I24, &[a, b, c]) => i32::from_le_bytes([0, a, b, c]) as f32 / 2147483648.0,
            (Self::I32, &[a, b, c, d]) => i32::from_le_bytes([a, b, c, d]) as f32 / 2147483648.0,
            _ => unreachable!("split by the encoding's own length"),
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub(crate) struct Layout {
    pub encoding: Encoding,
    pub channels: usize,
    /// What the channels are multiplied by before they are added up.
    pub gain: f32,
}

impl Layout {
    /// The channels of a microphone hear the same voice, so they are averaged.
    pub fn microphone(encoding: Encoding, channels: usize) -> Self {
        Self {
            encoding,
            channels,
            gain: 1.0 / channels as f32,
        }
    }

    /// A call plays on the front pair of a surround output and leaves the rest silent. Averaging
    /// all eight channels would make it four times too quiet.
    pub fn playback(encoding: Encoding, channels: usize) -> Self {
        Self {
            encoding,
            channels,
            gain: 1.0 / channels.min(2) as f32,
        }
    }

    pub fn frame_bytes(&self) -> usize {
        self.channels * self.encoding.bytes()
    }

    pub fn to_mono(self, interleaved: &[u8]) -> Vec<f32> {
        interleaved
            .chunks_exact(self.frame_bytes())
            .map(|frame| {
                let sum: f32 = frame
                    .chunks_exact(self.encoding.bytes())
                    .map(|sample| self.encoding.read(sample))
                    .sum();
                sum * self.gain
            })
            .collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_encoding_reads_a_half() {
        let half: [(Encoding, &[u8]); 4] = [
            (Encoding::F32, &0.5f32.to_le_bytes()),
            (Encoding::I16, &[0x00, 0x40]),
            (Encoding::I24, &[0x00, 0x00, 0x40]),
            (Encoding::I32, &[0x00, 0x00, 0x00, 0x40]),
        ];
        for (encoding, bytes) in half {
            assert_eq!(Layout::microphone(encoding, 1).to_mono(bytes), [0.5]);
        }
        let negative = Layout::microphone(Encoding::I24, 1).to_mono(&[0x00, 0x00, 0xC0]);
        assert_eq!(negative, [-0.5]);
    }

    #[test]
    fn a_voice_keeps_its_level_in_stereo_and_in_surround() {
        let bytes = |samples: &[f32]| -> Vec<u8> {
            samples
                .iter()
                .flat_map(|sample| sample.to_le_bytes())
                .collect()
        };
        let stereo = bytes(&[0.5, 0.5, 0.25, 0.25]);
        let surround = bytes(&[0.5, 0.5, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]);
        assert_eq!(
            Layout::playback(Encoding::F32, 2).to_mono(&stereo),
            [0.5, 0.25]
        );
        assert_eq!(Layout::playback(Encoding::F32, 8).to_mono(&surround), [0.5]);
        assert_eq!(
            Layout::microphone(Encoding::F32, 4).to_mono(&bytes(&[0.5; 4])),
            [0.5]
        );
    }
}
