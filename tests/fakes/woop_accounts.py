"""A stand-in WoopSocial client for tests with a fake publisher: it only lists
the connected accounts, one per platform, which publish_clips reads before
it sends (the exact accounts every row keeps)."""

from publish.woopsocial import PLATFORMS


class AccountsOnly:
    def __init__(self, *extra: dict):
        self.extra = list(extra)

    def social_accounts(self, project_id: str = "") -> list[dict]:
        return [{"id": f"acct-{key}", "platform": wire, "username": f"{key}-account"}
                for key, wire in PLATFORMS.items()] + self.extra

    def projects(self) -> list[dict]:
        return [{"id": "proj1"}]
