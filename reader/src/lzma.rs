//! Unpacks one plain LZMA stream (lc 3, lp 0, pb 0). For a big script it saves a fifth against deflate and this file
//! is smaller than an inflater. build.rs unpacks the same bytes with the same code and compares them with the original.

struct Coder<'a> {
    packed: &'a [u8],
    range: u32,
    code: u32,
}

impl Coder<'_> {
    fn next(&mut self) -> u32 {
        let (first, rest) = self.packed.split_first().unwrap_or((&0, &[]));
        self.packed = rest;
        *first as u32
    }

    fn bit(&mut self, chance: &mut u16) -> usize {
        if self.range < 1 << 24 {
            self.range <<= 8;
            self.code = self.code << 8 | self.next();
        }
        let bound = (self.range >> 11) * *chance as u32;
        if self.code < bound {
            self.range = bound;
            *chance += (2048 - *chance) >> 5;
            0
        } else {
            self.range -= bound;
            self.code -= bound;
            *chance -= *chance >> 5;
            1
        }
    }

    fn even(&mut self, bits: u32) -> usize {
        let mut out = 0;
        for _ in 0..bits {
            if self.range < 1 << 24 {
                self.range <<= 8;
                self.code = self.code << 8 | self.next();
            }
            self.range >>= 1;
            let one = self.code >= self.range;
            if one {
                self.code -= self.range;
            }
            out = out << 1 | one as usize;
        }
        out
    }

    fn tree(&mut self, chances: &mut [u16], bits: u32) -> usize {
        let mut at = 1;
        for _ in 0..bits {
            at = at << 1 | self.bit(&mut chances[at]);
        }
        at - (1 << bits)
    }

    fn turned(&mut self, chances: &mut [u16], bits: u32) -> usize {
        let (mut at, mut out) = (1, 0);
        for i in 0..bits {
            let one = self.bit(&mut chances[at]);
            at = at << 1 | one;
            out |= one << i;
        }
        out
    }
}

const EVEN: u16 = 1024;

struct Length {
    choice: [u16; 2],
    low: [u16; 8],
    mid: [u16; 8],
    high: [u16; 256],
}

impl Length {
    fn new() -> Length {
        Length { choice: [EVEN; 2], low: [EVEN; 8], mid: [EVEN; 8], high: [EVEN; 256] }
    }
    fn read(&mut self, c: &mut Coder) -> usize {
        if c.bit(&mut self.choice[0]) == 0 {
            c.tree(&mut self.low, 3)
        } else if c.bit(&mut self.choice[1]) == 0 {
            8 + c.tree(&mut self.mid, 3)
        } else {
            16 + c.tree(&mut self.high, 8)
        }
    }
}

pub fn unpack(packed: &[u8], size: usize) -> Vec<u8> {
    let mut c = Coder { packed: &packed[1..], range: u32::MAX, code: 0 };
    for _ in 0..4 {
        c.code = c.code << 8 | c.next();
    }
    let mut out: Vec<u8> = Vec::with_capacity(size);
    let mut literal = vec![EVEN; 0x300 * 8];
    let (mut is_match, mut is_rep, mut rep0, mut rep0_long, mut rep1, mut rep2) = ([EVEN; 12], [EVEN; 12], [EVEN; 12], [EVEN; 12], [EVEN; 12], [EVEN; 12]);
    let (mut slots, mut special, mut align) = ([[EVEN; 64]; 4], [EVEN; 128], [EVEN; 16]);
    let (mut length, mut again) = (Length::new(), Length::new());
    let mut far = [0usize; 4];
    let mut state = 0;
    while out.len() < size {
        if c.bit(&mut is_match[state]) == 0 {
            let chances = &mut literal[0x300 * (out.last().map_or(0, |b| *b as usize) >> 5)..][..0x300];
            let mut sign = 1;
            if state >= 7 {
                let mut near = out[out.len() - far[0] - 1] as usize;
                while sign < 0x100 {
                    let wanted = near >> 7 & 1;
                    near <<= 1;
                    let one = c.bit(&mut chances[((1 + wanted) << 8) + sign]);
                    sign = sign << 1 | one;
                    if one != wanted {
                        break;
                    }
                }
            }
            while sign < 0x100 {
                sign = sign << 1 | c.bit(&mut chances[sign]);
            }
            out.push(sign as u8);
            state = [0, 0, 0, 0, 1, 2, 3, 4, 5, 6, 4, 5][state];
            continue;
        }
        let long = state >= 7;
        let count;
        if c.bit(&mut is_rep[state]) == 1 {
            if c.bit(&mut rep0[state]) == 0 {
                if c.bit(&mut rep0_long[state]) == 0 {
                    state = if long { 11 } else { 9 };
                    out.push(out[out.len() - far[0] - 1]);
                    continue;
                }
            } else {
                let which = if c.bit(&mut rep1[state]) == 0 { 1 } else { 2 + c.bit(&mut rep2[state]) };
                far[..=which].rotate_right(1);
            }
            count = again.read(&mut c);
            state = if long { 11 } else { 8 };
        } else {
            far.rotate_right(1);
            count = length.read(&mut c);
            state = if long { 10 } else { 7 };
            let slot = c.tree(&mut slots[count.min(3)], 6);
            far[0] = slot;
            if slot >= 4 {
                let bits = (slot as u32 >> 1) - 1;
                let base = (2 | slot & 1) << bits;
                far[0] = base + if slot < 14 { c.turned(&mut special[base - slot..], bits) } else { (c.even(bits - 4) << 4) + c.turned(&mut align, 4) };
            }
        }
        for _ in 0..count + 2 {
            out.push(out[out.len() - far[0] - 1]);
        }
    }
    out
}
