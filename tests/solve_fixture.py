"""A solve command, as a minigame repo would write it: drive one player of one team to the win."""

import os
import sys
import urllib.request

REQUIRED = ("GF_BASE_URL", "GF_TEAM_ID", "GF_TEAM_HANDLE", "GF_USER_ID", "GF_PLAYER_HANDLE")

if not all(os.environ.get(name) for name in REQUIRED):
    sys.exit(3)
request = urllib.request.Request(
    f"{os.environ['GF_BASE_URL']}/solve",
    data=b"",
    method="POST",
    headers={"X-Team-Id": os.environ["GF_TEAM_ID"], "X-User-Id": os.environ["GF_USER_ID"]},
)
urllib.request.urlopen(request, timeout=5).close()
