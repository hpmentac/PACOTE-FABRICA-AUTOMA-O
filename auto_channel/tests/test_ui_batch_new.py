from __future__ import annotations

import pytest

pytest.importorskip("customtkinter")

from auto_channel.ui.views import batch_new


class _Control:
    def __init__(self, value):
        self.value = value

    def get(self):
        return self.value


def test_batch_new_args_include_visual_plan_gate_when_enabled():
    view = object.__new__(batch_new.BatchNewView)
    view._tog_visual_gate = _Control(True)
    view._tog_overlays = _Control(True)
    view._tog_broll = _Control(True)
    view._tog_flow = _Control(True)
    view._tog_captions = _Control(True)
    view._tog_motion = _Control(True)
    view._seg_quality = _Control("720p")
    view._seg_aspect = _Control("16:9")
    view._sld_duration = _Control(1200)
    view._sld_flow_budget = _Control(22)

    args = view._toggles_to_args()

    assert "--gate-visual-plan" in args
