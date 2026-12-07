use super::*;
use crate::mix_schedule::MixSchedule;

pub(super) struct MixPlaySkins {
    schedule: MixSchedule,
    current_mode: KeyMode,
    pub(super) initial_generation: u64,
    pub(super) alternate_generation: Option<u64>,
    pub(super) session_mode: SessionMode,
    sp_offsets: SkinOffsetValues,
    dp_offsets: SkinOffsetValues,
    initial_load_state: Option<bmz_skin::LuaLoadRuntimeState>,
    pub(super) standby_videos: Vec<ActiveSkinVideoSource>,
}

impl MixPlaySkins {
    pub(super) fn new(
        schedule: MixSchedule,
        initial_generation: u64,
        session_mode: SessionMode,
        runtime_state: bmz_skin::LuaLoadRuntimeState,
        skin: &SkinConfig,
    ) -> Self {
        let offsets = |mode| {
            let selection = play_skin_selection_for_session(skin, mode, session_mode);
            skin_offset_values_from_config(selection.offsets)
        };
        Self {
            current_mode: schedule.initial_mode(),
            schedule,
            initial_generation,
            alternate_generation: None,
            session_mode,
            sp_offsets: offsets(KeyMode::K7),
            dp_offsets: offsets(KeyMode::K14),
            initial_load_state: Some(runtime_state),
            standby_videos: Vec::new(),
        }
    }

    pub(super) fn alternate_mode(&self) -> Option<KeyMode> {
        self.schedule.alternate_mode()
    }
}

impl WinitApp {
    pub(super) fn preload_alternate_mix_skin(&mut self, generation: u64) {
        let Some(mix) = self.skin.mix.as_mut().filter(|mix| mix.initial_generation == generation)
        else {
            return;
        };
        let Some(runtime_state) = mix.initial_load_state.take() else { return };
        let Some(mode) = mix.alternate_mode() else { return };
        let session_mode = mix.session_mode;
        let runtime_state =
            self.play_skin_load_state(mode, session_mode, mix_lua_load_state(mode, runtime_state));
        let alternate_generation =
            self.queue_play_skin_decode(mode, session_mode, runtime_state, Some("play-alternate"));
        if alternate_generation.is_none() {
            tracing::error!(
                ?mode,
                "mixed play skin switch unavailable because preload could not be queued"
            );
        }
        if let Some(mix) = self.skin.mix.as_mut() {
            mix.alternate_generation = alternate_generation;
        }
    }

    pub(super) fn apply_mix_play_skin(&mut self, snapshot: &mut RenderSnapshot) {
        let margin = self
            .play
            .active_play
            .as_ref()
            .map_or(0, |play| play.running.seek_chart.metadata.start_note_margin.0);
        let Some(mix) = self.skin.mix.as_mut() else { return };
        let chart_us = snapshot.time.0.saturating_sub(margin);
        let chart_ms = chart_us.div_euclid(1_000);
        let mut mode = mix.current_mode;
        if self.renderer.has_standby_play_skin_context() {
            (mode, snapshot.mix_fade_alpha) = mix.schedule.presentation_at_us(chart_us);
            if snapshot.fadeout_elapsed_ms.is_none() && snapshot.failed_elapsed_ms.is_none() {
                snapshot.mix_switch_notice = mix.schedule.notice_at_ms(chart_ms);
            }
        }
        if mode != mix.current_mode && self.renderer.swap_play_skin_contexts() {
            let current = self.skin.skin_video_sources.remove(&SkinKind::Play).unwrap_or_default();
            let next = std::mem::replace(&mut mix.standby_videos, current);
            if !next.is_empty() {
                self.skin.skin_video_sources.insert(SkinKind::Play, next);
            }
            mix.current_mode = mode;
            tracing::info!(?mode, chart_ms, "mixed play skin switched");
        }
        let mode = mix.current_mode;
        snapshot.key_mode = mode;
        snapshot.skin_attempt.effective_key_mode = Some(mode);
        let mut offsets = if mode == KeyMode::K7 { mix.sp_offsets } else { mix.dp_offsets };
        for id in [1, 2] {
            if let (Some(mut configured), Some(projected)) =
                (offsets.get(id), snapshot.skin_offsets.get(id))
            {
                // The gameplay snapshot supplies the live turntable angle in offset 1/2.
                configured.r = projected.r;
                offsets.set(id, configured);
            }
        }
        snapshot.skin_offsets = offsets;

        if mix.schedule.is_grace_at_ms(chart_ms) {
            snapshot.visible_notes.iter_mut().for_each(Vec::clear);
            snapshot.visible_mines.iter_mut().for_each(Vec::clear);
            snapshot.visible_potions.iter_mut().for_each(Vec::clear);
            snapshot.visible_long_notes.clear();
            snapshot.visible_free_zones.clear();
        } else if let Some(next) = mix.schedule.next_switch_at_ms(chart_ms) {
            let cutoff = next.saturating_mul(1_000).saturating_add(margin);
            snapshot.visible_long_notes.retain(|note| note.start_time.0 < cutoff);
            snapshot.visible_free_zones.retain(|zone| zone.start_time.0 < cutoff);
            for lane in &mut snapshot.visible_notes {
                lane.retain(|note| note.time.0 < cutoff);
            }
            for lane in snapshot.visible_mines.iter_mut().chain(&mut snapshot.visible_potions) {
                lane.retain(|note| note.time.0 < cutoff);
            }
        }
    }
}

pub(super) fn mix_lua_load_state(
    mode: KeyMode,
    mut state: bmz_skin::LuaLoadRuntimeState,
) -> bmz_skin::LuaLoadRuntimeState {
    extend_bmz_key_mode_lua_state(&mut state.number_values, &mut state.option_values, mode);
    state
}
