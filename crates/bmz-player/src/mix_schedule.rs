use bmz_core::lane::KeyMode;
use bmz_render::snapshot::MixSwitchNotice;

const NOTICE_MS: i64 = 3_000;
const FADE_OUT_US: i64 = 170_000;
const FADE_TOTAL_US: i64 = 420_000;

#[derive(Clone)]
pub(crate) struct MixSchedule {
    initial: KeyMode,
    switches: Vec<Switch>,
}

#[derive(Clone)]
struct Switch {
    at_ms: i64,
    grace_end_ms: i64,
    mode: KeyMode,
}

impl MixSchedule {
    pub(crate) fn from_env() -> Option<Self> {
        let schedule = std::env::var("BMZ_MIX_SCHEDULE").ok()?;
        let grace = std::env::var("BMZ_MIX_GRACE_ENDS").ok();
        match Self::parse(&schedule, grace.as_deref()) {
            Ok(schedule) => Some(schedule),
            Err(error) => {
                tracing::warn!(error, "invalid BMZ mix schedule");
                None
            }
        }
    }

    pub(crate) fn parse(schedule: &str, grace: Option<&str>) -> Result<Self, &'static str> {
        fn mode(value: &str) -> Result<KeyMode, &'static str> {
            match value.trim() {
                "7" => Ok(KeyMode::K7),
                "14" => Ok(KeyMode::K14),
                _ => Err("expected mode 7 or 14"),
            }
        }
        let mut entries = schedule.split(',');
        let initial = mode(entries.next().unwrap_or_default())?;
        let mut switches = Vec::new();
        let mut previous_at = -1;
        let mut previous_mode = initial;
        for entry in entries {
            let (at_ms, next_mode) = entry.split_once(':').ok_or("expected milliseconds:mode")?;
            let at_ms = at_ms.trim().parse().map_err(|_| "invalid switch time")?;
            let next_mode = mode(next_mode)?;
            if at_ms <= previous_at || next_mode == previous_mode {
                return Err("switch times must increase and modes must alternate");
            }
            switches.push(Switch { at_ms, grace_end_ms: at_ms, mode: next_mode });
            previous_at = at_ms;
            previous_mode = next_mode;
        }
        if let Some(grace) = grace {
            let ends: Vec<i64> = grace
                .split(',')
                .map(|end| end.trim().parse())
                .collect::<Result<_, _>>()
                .map_err(|_| "invalid grace end time")?;
            if ends.len() != switches.len() {
                return Err("expected one grace end per switch");
            }
            for index in 0..switches.len() {
                let end = ends[index];
                if end < switches[index].at_ms
                    || switches.get(index + 1).is_some_and(|next| end > next.at_ms)
                {
                    return Err("grace end must fall between this and the following switch");
                }
                switches[index].grace_end_ms = end;
            }
        }
        Ok(Self { initial, switches })
    }

    pub(crate) fn initial_mode(&self) -> KeyMode {
        self.initial
    }

    pub(crate) fn alternate_mode(&self) -> Option<KeyMode> {
        self.switches.first().map(|switch| switch.mode)
    }

    fn switch_count_at_ms(&self, ms: i64) -> usize {
        self.switches.partition_point(|switch| switch.at_ms <= ms)
    }

    pub(crate) fn mode_at_ms(&self, ms: i64) -> KeyMode {
        let count = self.switch_count_at_ms(ms);
        if count == 0 { self.initial } else { self.switches[count - 1].mode }
    }

    pub(crate) fn is_grace_at_ms(&self, ms: i64) -> bool {
        let count = self.switch_count_at_ms(ms);
        count > 0 && ms < self.switches[count - 1].grace_end_ms
    }

    pub(crate) fn next_switch_at_ms(&self, ms: i64) -> Option<i64> {
        self.switches.get(self.switch_count_at_ms(ms)).map(|switch| switch.at_ms)
    }

    pub(crate) fn notice_at_ms(&self, ms: i64) -> Option<MixSwitchNotice> {
        let next = self.switches.get(self.switch_count_at_ms(ms))?;
        let remaining = next.at_ms.saturating_sub(ms);
        if remaining >= NOTICE_MS {
            return None;
        }
        let enter = ease((NOTICE_MS - remaining) as f32 / 180.0);
        let leave = ease(remaining as f32 / 180.0);
        Some(MixSwitchNotice {
            next_mode: next.mode,
            seconds: ((remaining + 999) / 1_000) as u8,
            alpha: enter.min(leave),
        })
    }

    pub(crate) fn presentation_at_us(&self, us: i64) -> (KeyMode, f32) {
        let count = self.switch_count_at_ms(us.div_euclid(1_000));
        if count == 0 {
            return (self.initial, 0.0);
        }
        let switch = &self.switches[count - 1];
        let duration = (switch.grace_end_ms - switch.at_ms).min(FADE_TOTAL_US / 1_000) * 1_000;
        let elapsed = us - switch.at_ms * 1_000;
        if elapsed >= duration {
            return (switch.mode, 0.0);
        }
        let fade_out = duration * FADE_OUT_US / FADE_TOTAL_US;
        if elapsed < fade_out {
            let previous = if count == 1 { self.initial } else { self.switches[count - 2].mode };
            (previous, ease(elapsed as f32 / fade_out as f32))
        } else {
            (switch.mode, ease((duration - elapsed) as f32 / (duration - fade_out) as f32))
        }
    }
}

fn ease(progress: f32) -> f32 {
    let t = progress.clamp(0.0, 1.0);
    t * t * (3.0 - 2.0 * t)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn chart_boundaries_select_mode_and_grace_independently() {
        let mix = MixSchedule::parse("7,20400:14,52000:7", Some("22400,54000")).unwrap();
        assert_eq!(mix.mode_at_ms(-1), KeyMode::K7);
        assert_eq!(mix.mode_at_ms(20_399), KeyMode::K7);
        assert_eq!(mix.next_switch_at_ms(20_399), Some(20_400));
        assert_eq!(mix.mode_at_ms(20_400), KeyMode::K14);
        assert!(mix.is_grace_at_ms(20_400));
        assert!(!mix.is_grace_at_ms(22_400));
        assert_eq!(mix.mode_at_ms(52_000), KeyMode::K7);
        assert_eq!(mix.next_switch_at_ms(52_000), None);
    }

    #[test]
    fn rejects_ambiguous_boundaries() {
        assert!(MixSchedule::parse("7,10:14,10:7", None).is_err());
        assert!(MixSchedule::parse("7,10:7", None).is_err());
        assert!(MixSchedule::parse("7,10:14", Some("9")).is_err());
        assert!(MixSchedule::parse("7,10:14,12:7", Some("13,14")).is_err());
    }

    #[test]
    fn notice_counts_down_and_eases_in_and_out_for_both_modes() {
        let mix = MixSchedule::parse("7,4000:14,9000:7", None).unwrap();
        assert_eq!(mix.notice_at_ms(1_000), None);
        let entering = mix.notice_at_ms(1_090).unwrap();
        assert_eq!((entering.next_mode, entering.seconds), (KeyMode::K14, 3));
        assert_eq!(entering.alpha, 0.5);
        assert_eq!(mix.notice_at_ms(2_000).unwrap().seconds, 2);
        let leaving = mix.notice_at_ms(3_910).unwrap();
        assert_eq!((leaving.seconds, leaving.alpha), (1, 0.5));
        assert_eq!(mix.notice_at_ms(4_000), None);
        assert_eq!(mix.notice_at_ms(6_500).unwrap().next_mode, KeyMode::K7);
    }

    #[test]
    fn grace_fade_swaps_at_black_without_delaying_the_input_boundary() {
        let mix = MixSchedule::parse("7,4000:14,9000:7", Some("6000,9100")).unwrap();
        assert_eq!(mix.presentation_at_us(3_999_999), (KeyMode::K7, 0.0));
        assert_eq!(mix.mode_at_ms(4_000), KeyMode::K14);
        assert_eq!(mix.presentation_at_us(4_000_000), (KeyMode::K7, 0.0));
        assert_eq!(mix.presentation_at_us(4_085_000), (KeyMode::K7, 0.5));
        assert_eq!(mix.presentation_at_us(4_170_000), (KeyMode::K14, 1.0));
        assert_eq!(mix.presentation_at_us(4_295_000), (KeyMode::K14, 0.5));
        assert_eq!(mix.presentation_at_us(4_420_000), (KeyMode::K14, 0.0));
        assert_eq!(mix.presentation_at_us(9_040_475).0, KeyMode::K14);
        assert_eq!(mix.presentation_at_us(9_040_476), (KeyMode::K7, 1.0));
        assert_eq!(mix.presentation_at_us(9_100_000), (KeyMode::K7, 0.0));
        let immediate = MixSchedule::parse("14,4000:7", None).unwrap();
        assert_eq!(immediate.presentation_at_us(4_000_000), (KeyMode::K7, 0.0));
    }
}
