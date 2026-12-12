from pydantic import BaseModel, Field, field_validator

DeviceDict = dict[str, float | int | str]


class AudioMidiDeviceSpec(BaseModel, frozen=True):
    """Candidate device names; consumers define selection and matching policy."""

    name: str
    audio_device_names: list[str] = Field(default_factory=list)
    midi_input_names: list[str] = Field(default_factory=list)

    @field_validator('name')
    @classmethod
    def validate_name(cls, value: str) -> str:
        if not value.strip():
            raise ValueError('must not be empty')
        return value

    @field_validator('audio_device_names', 'midi_input_names')
    @classmethod
    def validate_names(cls, values: list[str]) -> list[str]:
        if any(not value.strip() for value in values):
            raise ValueError('must not contain empty values')
        return values
