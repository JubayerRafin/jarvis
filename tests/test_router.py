import pytest

from jarvis.core.router import ModelRouter, TokenUsage, UnknownModelError, estimate_tokens


@pytest.fixture
def router(settings):
    return ModelRouter(settings)


def test_basic_cost(router):
    # 100K prompt is at the long-context threshold, so standard rates apply
    assert router.cost("claude-haiku-5-5", TokenUsage(100_000, 100_000)) == pytest.approx(0.06)
    assert router.cost("claude-opus-5-5", TokenUsage(10_000, 2_000)) == pytest.approx(0.08)


def test_cache_tokens_priced_separately(router):
    usage = TokenUsage(input_tokens=1_000, output_tokens=500, cache_write_tokens=10_000,
                       cache_read_tokens=100_000)
    # 1000*2 + 10000*2.5 + 100000*0.10 + 500*10 = 42,000 per million
    assert router.cost("claude-sonnet-5-5", usage) == pytest.approx(0.042)


def test_long_context_rates(router):
    usage = TokenUsage(input_tokens=150_000, output_tokens=1_000)
    # Above 100K prompt tokens Haiku 5.5 bills $0.50 / $2.50
    assert router.cost("claude-haiku-5-5", usage) == pytest.approx(0.0775)
    short = TokenUsage(input_tokens=90_000, output_tokens=1_000)
    assert router.cost("claude-haiku-5-5", short) == pytest.approx(0.0095)


def test_long_context_counts_cached_tokens(router):
    usage = TokenUsage(input_tokens=1_000, output_tokens=0, cache_read_tokens=120_000)
    # long rates x5: input 0.50, cache read 0.05
    assert router.cost("claude-haiku-5-5", usage) == pytest.approx((1_000 * 0.5 + 120_000 * 0.05) / 1e6)


def test_fallback_billed_at_higher_price(router):
    usage = TokenUsage(10_000, 1_000)
    opus55 = router.cost("claude-opus-5-5", usage)
    opus48 = router.cost("claude-opus-4-8", usage)
    assert opus48 > opus55
    assert router.billed_cost("claude-opus-5-5", "claude-opus-4-8", usage) == opus48
    assert router.billed_cost("claude-opus-5-5", "claude-opus-5-5", usage) == opus55
    # Unknown fallback model: charge the most expensive configured price.
    assert router.billed_cost("claude-haiku-5-5", "claude-mystery", usage) == opus48


def test_tier_routing(router):
    assert router.spec(router.tier_for_kind("routine")).model == "claude-haiku-5-5"
    assert router.spec(router.tier_for_kind("writing")).model == "claude-sonnet-5-5"
    assert router.spec(router.tier_for_kind("paper")).model == "claude-opus-5-5"
    assert router.tier_for_kind("something-new") == "cheap"
    assert router.spec(router.triage_tier).effort == "low"


def test_worst_case_uses_max_tokens(router):
    spec = router.spec("strong")
    assert router.worst_case_cost("strong", 1_000) == pytest.approx(
        (1_000 * 4 + spec.max_tokens * 20) / 1e6)


def test_task_estimate_scales_with_typical_calls(router):
    spec = router.spec("cheap")
    expected = (2_000 * spec.typical_calls * 0.10 + spec.typical_output_tokens * spec.typical_calls * 0.50) / 1e6
    assert router.estimate_task_cost("cheap", 2_000) == pytest.approx(expected)


def test_unknown_model_and_tier(router):
    with pytest.raises(UnknownModelError):
        router.cost("gpt-x", TokenUsage(1, 1))
    with pytest.raises(UnknownModelError):
        router.spec("nope")


def test_estimate_tokens_is_rough_but_monotonic():
    assert estimate_tokens("a" * 350) == 150
    assert estimate_tokens("short") < estimate_tokens("a much longer piece of text " * 20)
