"""FordPass Last Charge must match a local charge unplugged long after completion.

Live case 13.12.2026: the local charge stored the plug-out time (15:32:41) as
end_time, FordPass reported the transfer end (15:13:59). The 15-minute end
tolerance made the dataset look unrelated and it was stored a second time.
"""
from __future__ import annotations

import ast
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import TestCase

ROOT = Path(__file__).resolve().parents[1] / "custom_components" / "ford_triplog"
NAMES = {
    "_snapshot_attribute",
    "_parse_fordpass_datetime",
    "_fordpass_snapshot_times",
    "_local_charge_end_candidates",
    "_closest_fordpass_end",
    "_archived_charge_represents_snapshot",
}


def _load_methods():
    methods = []
    for path in [ROOT / "coordinator.py", *sorted(ROOT.glob("coordinator_*.py"))]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                methods += [
                    item for item in node.body
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and item.name in NAMES
                ]
    assert {m.name for m in methods} == NAMES, {m.name for m in methods}

    class DtUtil:
        UTC = timezone.utc

        @staticmethod
        def parse_datetime(value):
            try:
                return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            except (TypeError, ValueError):
                return None

    def optional_float(value):
        try:
            return None if value is None else float(value)
        except (TypeError, ValueError):
            return None

    namespace = {
        "Any": object, "datetime": datetime, "timedelta": timedelta, "dt_util": DtUtil,
        "optional_float": optional_float, "_LOGGER": logging.getLogger(__name__),
    }
    module = ast.Module(
        body=[ast.ClassDef(name="M", bases=[], keywords=[], body=methods, decorator_list=[])],
        type_ignores=[],
    )
    exec(compile(ast.fix_missing_locations(module), "<late last charge>", "exec"), namespace)
    return namespace["M"]


M = _load_methods()

FORD_SNAPSHOT = {
    "state": "4.0",
    "attributes": {
        "chargerType": "AC_BASIC",
        "energyConsumed": 4.0,
        "energyTransferDuration": {
            "begin": "2026-12-13T13:45:09Z",
            "end": "2026-12-13T14:13:59Z",
            "totalTime": 1728,
        },
        "plugDetails": {
            "plugInTime": "2026-12-13T13:45:09Z",
            "plugOutTime": "2026-12-13T14:32:36Z",
        },
        "stateOfCharge": {"firstSOC": 74, "lastSOC": 80},
        "timeStamp": "2026-12-13T14:33:39Z",
    },
}

LOCAL_CHARGE = {
    "charge_id": "20261213T144511",
    "start_time": "2026-12-13T14:45:11.905770+01:00",
    "end_time": "2026-12-13T15:32:41.372136+01:00",
    "completion_time": "2026-12-13T14:13:55.934163+00:00",
    "start_soc": 74.0,
    "end_soc": 80.0,
}


class LateLastChargePlugTimeTests(TestCase):
    def test_unplugged_19_minutes_after_completion_matches(self):
        self.assertTrue(M._archived_charge_represents_snapshot(LOCAL_CHARGE, FORD_SNAPSHOT))

    def test_without_completion_time_plug_out_alone_does_not_match(self):
        charge = {k: v for k, v in LOCAL_CHARGE.items() if k != "completion_time"}
        self.assertFalse(M._archived_charge_represents_snapshot(charge, FORD_SNAPSHOT))

    def test_closest_end_uses_completion_time(self):
        ends = M._local_charge_end_candidates(
            LOCAL_CHARGE["end_time"], LOCAL_CHARGE["completion_time"]
        )
        _start, ford_end, local_end, drift = M._closest_fordpass_end(FORD_SNAPSHOT, ends)
        self.assertEqual(local_end, datetime(2026, 12, 13, 14, 13, 55, 934163, tzinfo=timezone.utc))
        # FordPass transfer end (14:13:59Z) or begin + totalTime (14:13:57Z),
        # whichever is closer to the local completion.
        transfer_end = datetime(2026, 12, 13, 14, 13, 59, tzinfo=timezone.utc)
        self.assertLessEqual(abs((ford_end - transfer_end).total_seconds()), 2)
        self.assertLess(drift, 5)

    def test_unrelated_charge_still_does_not_match(self):
        yesterday = {
            **LOCAL_CHARGE,
            "start_time": "2026-12-12T12:46:00+01:00",
            "end_time": "2026-12-12T16:58:00+01:00",
            "completion_time": "2026-12-12T15:58:00+00:00",
        }
        self.assertFalse(M._archived_charge_represents_snapshot(yesterday, FORD_SNAPSHOT))
