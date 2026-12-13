from collector.runner import _enabled_series, _legacy_collection_series


def test_v4_owned_series_remain_enabled_but_are_skipped_by_legacy_collector():
    config = {
        "series": [
            {"series_id": "SHAD_RUBIKA_TRAFFIC", "enabled": True, "collection_owner": "collector_v4"},
            {"series_id": "SHAD_RUBIKA_SESSIONS", "enabled": True, "collection_owner": "collector_v4"},
            {"series_id": "OTHER_SIGNAL", "enabled": True},
            {"series_id": "DISABLED_SIGNAL", "enabled": False},
        ]
    }

    assert [row["series_id"] for row in _enabled_series(config)] == [
        "SHAD_RUBIKA_TRAFFIC",
        "SHAD_RUBIKA_SESSIONS",
        "OTHER_SIGNAL",
    ]
    assert [row["series_id"] for row in _legacy_collection_series(config)] == ["OTHER_SIGNAL"]
