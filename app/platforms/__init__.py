"""Platform clients. Each exposes publish(account, secret, text, media_path) -> live URL, raising on failure.

These functions must only ever be called from publishing.publish(), which enforces the approval rule.
"""

from . import bluesky, fake, mastodon

CLIENTS = {"fake": fake, "mastodon": mastodon, "bluesky": bluesky}
LIMITS = {"fake": 5000, "mastodon": 500, "bluesky": 300}


class PublishError(Exception):
    pass
