// SPDX-License-Identifier: Apache-2.0
//! Stream decisions and exact repeated suffix detection. Borrow only the
//! decoded counters or one byte slice, never a socket or a callback.
use super::{Observation, Processor, Stream};
use crate::blood::check_trap;

pub(super) struct Blood;

const _: () = assert!(size_of::<Observation>() == 64 && align_of::<Observation>() == 8);
const _: () = assert!(size_of::<Stream>() == 96 && align_of::<Stream>() == 8);

unsafe extern "C" {
    fn zarya_stream(s: &mut Stream, now: &Observation, tokens: u64, thinking: u64, budget: u64);
    fn zarya_repetition(data: *const u8, len: usize, backtrack: bool) -> u64;
}

impl Processor for Blood {
    fn advance(s: &mut Stream, now: &Observation, tokens: u64, thinking: u64, budget: u64) {
        // SAFETY: both layouts follow the generated header. The state is
        // exclusively borrowed for the call, disjoint from the observation.
        unsafe { zarya_stream(s, now, tokens, thinking, budget) };
        check_trap();
    }

    fn repetition(text: &[u8], backtrack: bool) -> Option<usize> {
        // SAFETY: the borrowed bytes are read only for this call.
        let start = unsafe { zarya_repetition(text.as_ptr(), text.len(), backtrack) };
        check_trap();
        assert!(start <= text.len() as u64, "invalid Blood repetition offset");
        (start < text.len() as u64).then_some(start as usize)
    }
}

#[cfg(test)]
mod tests {
    use super::super::{Metrics, Piece, Reply, RustStream, Trouble, WINDOW, read_events};
    use super::*;
    use serde_json::{Value, json};
    use std::time::{Duration, Instant};

    #[test]
    fn counters_and_decisions_match() {
        let (mut rust, mut blood) = (Stream::default(), Stream::default());
        let mut now = Observation::default();
        for (i, tokens) in [0, 0, 2, 2, 1, 1 << 30, (1 << 30) + 1, u64::MAX, 0, 1].into_iter().enumerate() {
            match i {
                2 => now.has_tokens = true,
                3 => now.has_bytes = true,
                4 => now.has_draft_tokens = true,
                5 => now.size = WINDOW as u64,
                6 => now.size += 1999,
                7 => now.size += 1,
                8 => now.calls = 1,
                9 => now.finished = true,
                _ => {}
            }
            RustStream::advance(&mut rust, &now, tokens, 34 + i as u64, 10);
            Blood::advance(&mut blood, &now, tokens, 34 + i as u64, 10);
            assert_eq!(rust, blood, "event {i}");
        }
    }

    #[test]
    fn exact_distinct_and_backtracking_thresholds() {
        let mut seed = 1u64;
        for period in [1, 16, 2399, 2400, 2401, 16000] {
            let pattern: Vec<_> = (0..period).map(|_| {
                seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1);
                (seed >> 56) as u8
            }).collect();
            let text: Vec<_> = pattern.iter().copied().cycle().take(WINDOW + 2003).collect();
            for n in [0, 15, WINDOW - 1, WINDOW, WINDOW + 499, text.len()] {
                for backtrack in [true, false] {
                    assert_eq!(Blood::repetition(&text[..n], backtrack), RustStream::repetition(&text[..n], backtrack),
                               "period={period} len={n} backtrack={backtrack}");
                }
            }
        }
        for (repeated, expected) in [(255, 500), (256, 0)] {
            let mut text = vec![b'x'; WINDOW + 500];
            text[..500 - repeated].fill(b'y');
            assert_eq!(Blood::repetition(&text, true), Some(expected));
        }
    }

    fn wire(events: &[Value]) -> String {
        let mut input = String::from(": heartbeat\r\n\r\n");
        for event in events {
            input.push_str(&format!("data: {event}\r\n\r\n"));
        }
        input.push_str("data: [DONE]\n\n");
        input
    }

    fn replay<P: Processor>(input: &str, budget: u64) -> Value {
        let mut pieces = Vec::new();
        let mut collect = |part: Piece<'_>| pieces.push(match part {
            Piece::Tokens(n) => json!(["tokens", n]),
            Piece::Think(text) => json!(["think", text]),
            Piece::Text(text) => json!(["text", text]),
            Piece::Call(d) => json!(["call", d.index, d.name, d.bytes, d.tokens, d.draft_tokens]),
        });
        let (mut reply, mut metrics) = (Reply::default(), Metrics::default());
        reply.trouble = read_events::<P>(input.as_bytes(), budget, &mut collect, &mut reply,
                                         &mut metrics, Duration::from_secs(60)).err();
        let why = reply.trouble.as_ref().map(|e| match e {
            Trouble::Link(s) | Trouble::Unread(s) | Trouble::Refused(s) => s,
        });
        let calls: Vec<_> = reply.calls.iter().map(|c| json!([c.id, c.name, c.args])).collect();
        json!([pieces, reply.think, reply.text, calls, reply.draft, reply.finish, reply.context,
               reply.written, reply.looped, why, metrics.event("turn", &reply, false)])
    }

    #[test]
    fn complete_streams_match() {
        let delta = |fields: Value| json!({"choices":[{"delta":fields}]});
        let answer = json!({"choices":[{"delta":{"content":"done"},"finish_reason":"stop"}]});
        let repeated = "猫🌍".repeat(3000);
        for events in [
            vec![delta(json!({"reasoning_content":"why","zarya_tokens":6})), answer.clone(),
                 json!({"usage":{"completion_tokens":55}}), json!({"usage":{"prompt_tokens":u64::MAX}})],
            vec![delta(json!({"tool_draft":{"text":"draft","name":"read"}})),
                 delta(json!({"tool_calls":[{"id":"id","function":{"name":"read","arguments":"{"}}]})),
                 delta(json!({"tool_calls":[{"index":0,"function":{"arguments":"}"}}]})),
                 json!({"choices":[{"finish_reason":"tool_calls"}]})],
            vec![delta(json!({"tool_progress":{"name":"read","index":0,"tokens":9}})), answer.clone()],
            vec![answer, delta(json!({"content":"late"}))],
            vec![delta(json!({"reasoning_content":repeated}))],
            vec![delta(json!({"content":repeated}))],
            vec![delta(json!({"tool_draft":{"text":repeated}}))],
            vec![delta(json!({"tool_calls":[{"function":{"arguments":repeated}}]}))],
            vec![delta(json!({"reasoning_content":"1234567890123456789012345678901234"})),
                 delta(json!({"reasoning_content":"5"}))],
        ] {
            let input = wire(&events);
            for budget in [0, 10] {
                assert_eq!(replay::<Blood>(&input, budget), replay::<RustStream>(&input, budget));
            }
        }
    }

    #[test]
    #[ignore = "release timing of SSE processing, excluding transport"]
    fn stream_speed() {
        use std::hint::black_box;
        fn time<P: Processor>(input: &str, rounds: u32) -> Duration {
            let start = Instant::now();
            for _ in 0..rounds {
                let (mut reply, mut metrics) = (Reply::default(), Metrics::default());
                let result = read_events::<P>(black_box(input.as_bytes()), 0, &mut |_| {},
                                              &mut reply, &mut metrics, Duration::from_secs(60));
                assert!(result.is_ok());
                black_box((reply, metrics));
            }
            start.elapsed() / rounds
        }
        for (count, rounds) in [(60, 200), (1800, 10)] {
            let mut events: Vec<_> = include_str!("talk.rs").split_inclusive('\n').cycle().take(count)
                .enumerate().map(|(i, text)| json!({"choices":[{"delta":{"content":text,"zarya_tokens":i+1}}]})).collect();
            events.push(json!({"choices":[{"finish_reason":"stop"}]}));
            let input = wire(&events);
            let expected = replay::<RustStream>(&input, 0);
            assert_eq!(expected[5], "stop");
            assert_eq!(replay::<Blood>(&input, 0), expected);
            let rust = time::<RustStream>(&input, rounds);
            let blood = time::<Blood>(&input, rounds);
            eprintln!("{} SSE bytes, {count} deltas, {rounds} runs: Rust {rust:?}, Blood {blood:?}", input.len());
        }
    }
}
