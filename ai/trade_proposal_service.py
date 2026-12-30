from typing import Dict, List


class TradeProposalService:
    """
    Deterministic trade proposal generator.
    Combines AI analysis with strategy recommendation to produce
    structured trade suggestions for the operator to review.

    Read-only — never calls broker, orchestrator, or risk modules.
    """

    @staticmethod
    def generate_trade_proposals(
        ai_analysis: Dict,
        strategy_recommendation: Dict,
    ) -> List[Dict]:
        """
        Produce a list of trade proposals.

        When the recommendation carries per_pair_bias (Trending and
        Ranging), each pair is judged only on its own entry there, so one
        pair can never lend its direction to another. Pairs that are
        NEUTRAL or missing get no proposal. Other regimes have no per-pair
        evidence and apply trade_bias to every pair.

        Returns:
            List of proposal dicts. Empty list if execution not allowed
            or no pair has a direction.
        """

        execution_allowed = bool(strategy_recommendation.get("execution_allowed", False))
        trade_bias = strategy_recommendation.get("trade_bias", "NEUTRAL")
        per_pair_bias = strategy_recommendation.get("per_pair_bias")
        risk_mode = strategy_recommendation.get("risk_mode", "AVOID")
        strategy_name = strategy_recommendation.get("recommended_strategy", "None")
        recommendation_reason = strategy_recommendation.get("reason", "")

        # Block proposals when execution not allowed or risk mode says avoid
        if not execution_allowed or risk_mode == "AVOID":
            return []

        # Position sizing by risk mode
        if risk_mode == "NORMAL":
            suggested_size = 1.0
        elif risk_mode == "REDUCED":
            suggested_size = 0.5
        else:
            return []

        try:
            confidence = int(ai_analysis.get("confidence", 0))
        except (ValueError, TypeError):
            confidence = 0

        pair_analysis = ai_analysis.get("pair_analysis", {})
        if not isinstance(pair_analysis, dict) or not pair_analysis:
            return []

        proposals = []
        for pair, note in pair_analysis.items():
            direction = (
                trade_bias
                if per_pair_bias is None
                else per_pair_bias.get(pair, "NEUTRAL")
            )
            if direction not in ("LONG", "SHORT"):
                continue
            proposals.append({
                "pair": pair,
                "direction": direction,
                "suggested_size": suggested_size,
                "confidence": confidence,
                "strategy": strategy_name,
                "reason": f"{recommendation_reason} | {note}" if note else recommendation_reason,
                "execution_allowed": execution_allowed,
            })

        return proposals
