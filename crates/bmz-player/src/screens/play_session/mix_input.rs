use std::collections::HashMap;

use bmz_core::input::{InputEvent, InputKind};
use bmz_gameplay::input::backend::{DeviceId, DeviceInputEvent, PhysicalControl};
use bmz_gameplay::input::translator::{InputTimingContext, InputTranslator, estimate_audio_time};

use super::*;
use crate::mix_schedule::MixSchedule;

pub(super) fn translator(
    profile: &ProfileConfig,
    mode: KeyMode,
    slots: GamepadSlotMap,
    margin: TimeUs,
) -> Box<dyn InputTranslator> {
    let bindings = |mode| DefaultInputTranslator {
        binding: lane_binding_for_chart_with_slots(&profile.input, mode, slots),
    };
    if mode == KeyMode::K14
        && let Some(schedule) = MixSchedule::from_env()
    {
        return Box::new(MixInput {
            schedule,
            margin,
            sp: bindings(KeyMode::K7),
            dp: bindings(KeyMode::K14),
            held: HashMap::new(),
        });
    }
    Box::new(bindings(mode))
}

struct MixInput {
    schedule: MixSchedule,
    margin: TimeUs,
    sp: DefaultInputTranslator,
    dp: DefaultInputTranslator,
    held: HashMap<(DeviceId, PhysicalControl), KeyMode>,
}

impl InputTranslator for MixInput {
    fn translate(
        &mut self,
        event: DeviceInputEvent,
        ctx: &InputTimingContext<'_>,
    ) -> Option<InputEvent> {
        let physical = (event.device, event.control.clone());
        let mode = match event.kind {
            InputKind::Press => {
                let time = estimate_audio_time(&event.timestamp, ctx);
                let chart_ms = time.0.saturating_sub(self.margin.0).div_euclid(1000);
                *self.held.entry(physical).or_insert_with(|| self.schedule.mode_at_ms(chart_ms))
            }
            // A control held across a skin change must release its original lane.
            InputKind::Release => self.held.remove(&physical)?,
        };
        if mode == KeyMode::K7 { &mut self.sp } else { &mut self.dp }.translate(event, ctx)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use bmz_gameplay::input::backend::DeviceTimestamp;
    use bmz_gameplay::input::binding::{BindingEntry, LaneBinding};
    use bmz_gameplay::input::translator::InputTimestampAnchor;
    use bmz_gameplay::session::PlayOffsets;

    #[test]
    fn release_across_switch_uses_original_mapping_and_next_press_uses_dp() {
        let key = PhysicalControl::KeyboardKey("Z".to_owned());
        let binding = |lane| DefaultInputTranslator {
            binding: LaneBinding {
                entries: vec![BindingEntry {
                    device: None,
                    control: key.clone(),
                    lane,
                    scratch_direction: None,
                }],
            },
        };
        let mut input = MixInput {
            schedule: MixSchedule::parse("7,3000:14", Some("5000")).unwrap(),
            margin: TimeUs(1_000_000),
            sp: binding(Lane::Key1),
            dp: binding(Lane::Key8),
            held: HashMap::new(),
        };
        let clock = AudioClock::stopped(48_000);
        let ctx = InputTimingContext {
            audio_clock: &clock,
            offsets: PlayOffsets { input_offset_us: 0, visual_offset_us: 0 },
            timestamp_anchor: Some(InputTimestampAnchor { monotonic_ns: 0, audio_time: TimeUs(0) }),
        };
        let mut lane = |ms, kind| {
            let event = DeviceInputEvent {
                device: DeviceId(1),
                control: key.clone(),
                timestamp: DeviceTimestamp::MonotonicNs(ms * 1_000_000u128),
                kind,
                bounce_policy: Default::default(),
            };
            input.translate(event, &ctx).unwrap().lane
        };
        assert_eq!(lane(3999u128, InputKind::Press), Lane::Key1);
        assert_eq!(lane(4000u128, InputKind::Release), Lane::Key1);
        assert_eq!(lane(4001u128, InputKind::Press), Lane::Key8);
    }
}
