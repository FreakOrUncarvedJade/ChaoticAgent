from ssa.common.ids import idempotency_key, new_id


def test_new_id_has_prefix_and_16_hex_chars():
    a, b = new_id("job"), new_id("job")
    assert a.startswith("job_")
    assert len(a) == len("job_") + 16
    assert a != b


def test_idempotency_key_ignores_dict_order():
    assert idempotency_key("solve", {"b": 2, "a": 1}) == idempotency_key("solve", {"a": 1, "b": 2})
