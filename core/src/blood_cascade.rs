// SPDX-License-Identifier: Apache-2.0
//! Host storage for the palette. Blood owns the transition clock, terminal
//! defaults, contrast, color interpolation and the decision to animate.
use super::{Cell, Screen, Tube};
use crate::blood::check_trap;

#[repr(C)]
#[derive(Default)]
struct State {
    start: f64,
    width: u64,
    height: u64,
    fg: u32,
    bg: u32,
    accent: u32,
    painted_fg: u32,
    painted_bg: u32,
    keep: u32,
    painted: bool,
    wave: bool,
}

#[repr(C)]
struct Change {
    now: f64,
    width: u64,
    height: u64,
    fg: u32,
    bg: u32,
    accent: u32,
    keep: u32,
    same: bool,
}
const _: () = assert!(size_of::<State>() == 56 && align_of::<State>() == 8);
const _: () = assert!(size_of::<Change>() == 48 && align_of::<Change>() == 8);

unsafe extern "C" {
    fn zarya_shades(stops: *const u32, n: usize, shades: *mut u32, size: usize) -> bool;
    fn zarya_palette_change(state: &mut State, change: &Change, shades: *const u32, size: usize,
                            shown: *const Cell, n: usize, from: *mut u32, len: usize) -> bool;
    fn zarya_palette_draw(state: &mut State, w: u64, h: u64, now: f64, lively: bool,
                          cells: *mut Cell, n: usize, shades: *const u32, size: usize,
                          from: *const u32, len: usize, previous: *const u32, old: usize,
                          backgrounds: *mut u32, count: usize) -> u8;
}

pub(super) fn tube(stops: &[u32], keep: u32) -> Option<Tube> {
    let mut shades = vec![0; 256];
    // SAFETY: distinct input and output buffers borrowed only for generation.
    let valid = unsafe { zarya_shades(stops.as_ptr(), stops.len(), shades.as_mut_ptr(), shades.len()) };
    check_trap();
    valid.then_some(Tube { shades, keep })
}

#[derive(Default)]
pub struct Palette {
    state: State,
    tube: Option<Tube>,
    from: Vec<[u32; 2]>,
    previous: Vec<u32>,
    backgrounds: Vec<u32>,
}

impl Palette {
    pub fn back(&self) -> u32 { self.state.bg }

    pub fn change(&mut self, screen: &Screen, tube: Option<Tube>, back: u32, text: u32, accent: u32, now: f64) {
        let change = Change {
            now, width: screen.w as u64, height: screen.h as u64,
            fg: text, bg: back, accent, keep: tube.as_ref().map_or(0, |t| t.keep), same: self.tube == tube,
        };
        let shades = tube.as_ref().map_or(&[][..], |t| t.shades.as_slice());
        if self.state.painted && self.from.len() < screen.shown.len() {
            self.from.resize(screen.shown.len(), [0; 2]);
        }
        let from = self.from.as_flattened_mut();
        // SAFETY: the old grid and shades are immutable. Only state and the
        // disjoint color snapshot are writable. No pointer escapes the call.
        let changed = unsafe {
            zarya_palette_change(&mut self.state, &change, shades.as_ptr(), shades.len(),
                                 screen.shown.as_ptr(), screen.shown.len(), from.as_mut_ptr(), from.len())
        };
        check_trap();
        if changed {
            self.tube = tube;
            if self.state.wave {
                std::mem::swap(&mut self.previous, &mut self.backgrounds);
                self.backgrounds.clear();
            }
        }
    }

    pub fn draw(&mut self, screen: &mut Screen, lively: bool, now: f64, paint: impl FnOnce(u32, u32)) -> bool {
        let shades = self.tube.as_ref().map_or(&[][..], |t| t.shades.as_slice());
        let from = self.from.as_flattened();
        self.backgrounds.resize(screen.cells.len(), 0);
        // SAFETY: state, current grid and current backgrounds are exclusive
        // outputs. Previous colors and shade lookup are disjoint inputs.
        let action = unsafe {
            zarya_palette_draw(&mut self.state, screen.w as u64, screen.h as u64, now, lively,
                               screen.cells.as_mut_ptr(), screen.cells.len(), shades.as_ptr(), shades.len(),
                               from.as_ptr(), from.len(), self.previous.as_ptr(), self.previous.len(),
                               self.backgrounds.as_mut_ptr(), self.backgrounds.len())
        };
        check_trap();
        match action {
            0 => false,
            1 => { paint(self.state.bg, self.state.fg); false }
            2 => true,
            _ => unreachable!("Blood palette action"),
        }
    }
}
