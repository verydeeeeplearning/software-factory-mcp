"""Pure Council rules: role quorum over authenticated decisions, without I/O or chat-supplied identity."""

from opsctl.models import ApprovalPolicy, PrincipalBinding


def evaluate(policy: ApprovalPolicy, decisions: list[dict], bindings: list[PrincipalBinding], now: float) -> dict:
    """Decide whether distinct, currently bound people fill every role slot of the policy.

    Each decision has a GitHub numeric ``actor_id``, ``decision`` (approve/reject), ``decided_at`` and
    ``expires_at``. Only an actor's own latest unexpired decision counts, so a later message by anyone else
    cannot replace it. One principal fills at most one slot, even with several roles or GitHub accounts.
    """
    if policy.expires_at.timestamp() <= now:
        return {"approved": False, "reason": "POLICY_EXPIRED", "missing_roles": [], "approvers": []}
    owners = {github_id: binding for binding in bindings for github_id in binding.github_ids}
    latest: dict[str, dict] = {}
    for item in sorted(decisions, key=lambda d: d["decided_at"]):
        binding = owners.get(item["actor_id"])
        if binding and item["expires_at"] > now:
            latest[binding.principal_id] = {**item, "binding": binding}
    rejected = sorted(p for p, d in latest.items() if d["decision"] == "reject")
    if rejected:
        return {"approved": False, "reason": "REJECTED", "rejected_by": rejected, "missing_roles": [], "approvers": []}
    candidates = {p: set(d["binding"].roles) for p, d in latest.items() if d["decision"] == "approve"}
    slots = [rule.role for rule in policy.rules for _ in range(rule.count)]
    assigned = _match(slots, candidates)
    missing = [role for index, role in enumerate(slots) if index not in assigned]
    return {"approved": not missing, "reason": None if not missing else "QUORUM_MISSING",
            "missing_roles": missing,
            "approvers": sorted(({"principal_id": p, "role": slots[i]} for i, p in assigned.items()),
                                key=lambda x: x["principal_id"])}


def _match(slots: list[str], candidates: dict[str, set[str]]) -> dict[int, str]:
    """Maximum bipartite matching of role slots to distinct principals (augmenting paths)."""
    owner: dict[int, str] = {}

    def assign(principal: str, seen: set[int]) -> bool:
        for index, role in enumerate(slots):
            if role in candidates[principal] and index not in seen:
                seen.add(index)
                if index not in owner or assign(owner[index], seen):
                    owner[index] = principal
                    return True
        return False

    for principal in sorted(candidates):
        assign(principal, set())
    return owner
