import os
# Review accounts come from repository variables in the checks; tests use neutral stand-ins.
os.environ.setdefault("REVIEW_OWNER", "example-owner")
os.environ.setdefault("REVIEW_BOT", "example-bot")
