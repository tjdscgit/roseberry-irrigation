from bridge.store import _col, build_query


def test_spaced_columns_are_quoted():
    assert _col("Cleared at") == '"Cleared at"'
    assert _col("Status") == "Status"


def test_query_encoding_keeps_timestamps_and_lists_intact():
    q = build_query([("Status", "in.(pending,sent)"), ('"Requested at"', "gt.2026-11-01T06:00:00+00:00")])
    assert q == "Status=in.(pending,sent)&%22Requested%20at%22=gt.2026-11-01T06%3A00%3A00%2B00%3A00"
