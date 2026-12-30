"""Each dashboard pair is judged on its own trend or range position."""

import pytest

from ai.strategy_recommendation_service import StrategyRecommendationService
from ai.trade_proposal_service import TradeProposalService


def _directions(regime, context, analysed=None):
    """Run the two services exactly as dashboard/app.py chains them."""
    analysis = {
        "regime": regime,
        "confidence": 85,
        "pair_analysis": {pair: "note" for pair in analysed or context},
    }
    recommendation = StrategyRecommendationService.recommend_strategy(
        analysis, context
    )
    proposals = TradeProposalService.generate_trade_proposals(
        analysis, recommendation
    )
    return {p["pair"]: p["direction"] for p in proposals}


def _trend(**pairs):
    return {pair: {"trend": trend} for pair, trend in pairs.items()}


def _range(**pairs):
    return {
        pair: {"position_in_range": position}
        for pair, position in pairs.items()
    }


@pytest.mark.parametrize(
    "regime, context, expected",
    [
        # A flat or mid-range pair no longer borrows its neighbour's trade.
        ("Trending", _trend(A="up", B="flat"), {"A": "LONG"}),
        ("Trending", _trend(A="down", B="flat"), {"A": "SHORT"}),
        ("Ranging", _range(A="LOWER", B="MIDDLE"), {"A": "LONG"}),
        ("Ranging", _range(A="UPPER", B="MIDDLE"), {"A": "SHORT"}),
        # Pairs that disagree each keep their own direction.
        ("Trending", _trend(A="up", B="down"), {"A": "LONG", "B": "SHORT"}),
        (
            "Ranging",
            _range(A="LOWER", B="UPPER"),
            {"A": "LONG", "B": "SHORT"},
        ),
        # Nothing directional means nothing proposed.
        ("Trending", _trend(A="flat", B="flat"), {}),
        ("Ranging", _range(A="MIDDLE", B="MIDDLE"), {}),
    ],
)
def test_each_pair_is_judged_on_its_own(regime, context, expected):
    assert _directions(regime, context) == expected


@pytest.mark.parametrize("regime", ["Trending", "Ranging"])
def test_pair_without_market_evidence_gets_no_proposal(regime):
    context = {"A": {"trend": "up", "position_in_range": "LOWER"}}
    assert _directions(regime, context, analysed=["A", "UNSEEN"]) == {
        "A": "LONG"
    }


def test_regimes_without_pair_evidence_are_unchanged():
    context = _trend(A="up", B="down")
    assert _directions("Risk-On", context) == {"A": "LONG", "B": "LONG"}
    assert _directions("Risk-Off", context) == {"A": "SHORT", "B": "SHORT"}
    assert _directions("Volatile", context) == {}
    assert _directions("UNKNOWN", context) == {}
