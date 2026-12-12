# Publish application status

Give your app a unique name. Set `status_model` to save a status file
when the app starts and stops.

```python
from reccy.reccy import Reccy, ReccyStatus

class WeatherStation(Reccy):
    name = "weather-station"
    status_model = ReccyStatus

app = WeatherStation()
try:
    app.start()
    print(app.status_path)
finally:
    app.close()
```

Put your work loop inside the `try` block. Call `publish_status()` periodically
so readers can check `updated_at` and detect stale reports after a crash.

If you enable RPC, protect shared state from concurrent commands. If shutdown
times out, retry `close()` before restarting.

For event subscribers, fetch a fresh status snapshot after connecting, after
each reconnect and periodically thereafter. Events can be missed while the
server registers a subscription.
