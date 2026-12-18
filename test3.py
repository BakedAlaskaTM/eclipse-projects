from datetime import datetime, timezone

delta = datetime.now(timezone.utc)-datetime.fromisoformat(None)
print(delta.total_seconds())
