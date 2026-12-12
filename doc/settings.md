# Save settings

Define the settings once as a Pydantic model. Use a `.toml` or `.json`
filename to choose the format.

```python
from pathlib import Path

from pydantic import BaseModel, Field
from reccy.configuration.settings import load, save

class Settings(BaseModel):
    interval: int = Field(30, gt=0, description="Seconds between readings.")

path = Path("weather.toml")
if not path.exists():
    save(path, Settings())
settings = load(path, Settings)
print(settings.interval)
```

Use JSON if you need to store `None`. If an empty mapping has a different
meaning from a missing field, pass `write_empty_dicts=True` to `save`.

## Give users a commented example

Write to a separate file so you leave the user's settings intact.

```python
from reccy.configuration.sample_config import write_sample_config

write_sample_config(Settings, Path("sample.toml"))
```

Field descriptions become comments. For required fields with constraints,
supply valid example defaults in a subclass if the generated values fail
validation.

See a [complete example](sample-config.toml) and a
[metadata example](sample-metadata.toml).
