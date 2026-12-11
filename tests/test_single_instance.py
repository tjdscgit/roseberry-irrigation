from bridge.__main__ import claim_single_instance

PORT = 47392   # not the real one, so this test works while the bridge is running


def test_second_copy_is_refused_until_the_first_stops():
    first = claim_single_instance(PORT)
    assert first is not None
    try:
        assert claim_single_instance(PORT) is None
    finally:
        first.close()
    again = claim_single_instance(PORT)
    assert again is not None
    again.close()
