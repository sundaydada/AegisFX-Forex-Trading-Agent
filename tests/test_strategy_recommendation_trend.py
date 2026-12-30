"""A Trending regime must follow the measured trend, never assume up."""

import pytest

from ai.strategy_recommendation_service import StrategyRecommendationService


def _bias(context, confidence=85):
    return StrategyRecommendationService.recommend_strategy(
        {"regime": "Trending", "confidence": confidence}, context
    )["trade_bias"]


@pytest.mark.parametrize("confidence", [55, 85])
@pytest.mark.parametrize(
    "trend, expected",
    [("up", "LONG"), ("down", "SHORT"), ("flat", "NEUTRAL"), (None, "NEUTRAL")],
)
def test_direction_follows_trend(trend, expected, confidence):
    assert _bias({"USD/CAD": {"trend": trend}}, confidence) == expected


def test_no_context_or_conflicting_trends_is_neutral():
    assert _bias(None) == "NEUTRAL"
    assert _bias({"A": {"trend": "up"}, "B": {"trend": "down"}}) == "NEUTRAL"
