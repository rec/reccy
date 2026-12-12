from copy import copy, deepcopy
from fractions import Fraction
from typing import Annotated

import pytest
import tyro
from pydantic import BaseModel, Field, TypeAdapter, ValidationError
from typing_extensions import TypeForm

from reccy.configuration import units
from reccy.configuration.tyro import unit_spec


@pytest.mark.parametrize('value', ['0:60', '1:00:60'])
def test_clock_seconds_reject_next_minute(value: str) -> None:
    with pytest.raises(ValidationError, match='Invalid seconds'):
        TypeAdapter(units.Seconds).validate_python(value)


@pytest.mark.parametrize(
    ('annotation', 'value', 'expected'),
    [
        (units.Seconds, '10ms', 0.01),
        (units.Seconds, 'ms', 0.001),
        (units.Seconds, '(1/3) ms', 1 / 3000),
        (units.Seconds, '1 ms / 3', 1 / 3000),
        (units.Hertz, '1000 / s', 1000.0),
        (units.Bytes, '3 * (1/3) byte', 1),
        (units.MusicalCents, '1 octave', 1200.0),
        (units.Seconds, '2 min', 120.0),
        (units.Seconds, '1:30', 90.0),
        (units.Seconds, '0:59', 59.0),
        (units.Seconds, '0:59.5', 59.5),
        (units.Seconds, '1:00:59.5', 3659.5),
        (units.Seconds, '0.5', 0.5),
        (units.Seconds, 0.5, 0.5),
        (units.Milliseconds, '0.0005s', 0.5),
        (units.WholeMilliseconds, '0.029s', 29),
        (units.Hertz, '2.4kHz', 2400.0),
        (units.WholeHertz, '48kHz', 48_000),
        (units.BitsPerSecond, '1.5Mbps', 1_500_000.0),
        (units.WholeBitsPerSecond, '160kbps', 160_000),
        (units.WholeKilobitsPerSecond, '1.2Mbps', 1200),
        (units.FramesPerSecond, '29.5fps', 29.5),
        (units.WholeFramesPerSecond, '30frame/s', 30),
        (units.Decibels, '-60dB', -60.0),
        (units.Pixels, '1kpx', 1000),
        (units.MusicalCents, '100 cents', 100.0),
        (units.Bytes, '2MB', 2_000_000),
        (units.Bytes, '2MiB', 2_097_152),
        (units.Bytes, '1KB', 1000),
        (units.Megabytes, '1GB', 1000),
    ],
)
def test_units_normalize_to_numbers(
    annotation: TypeForm[int | float], value: object, expected: int | float
) -> None:
    result = TypeAdapter(annotation).validate_python(value)
    assert result == expected
    assert isinstance(result, type(expected))
    if isinstance(value, str):
        assert hasattr(result, 'provenance')
        assert result.provenance == units.UnitProvenance(
            authored=value,
            normalized=expected,
            canonical_unit=CANONICAL_UNITS[annotation],
        )
    else:
        assert type(result) is type(expected)


@pytest.mark.parametrize(
    ('annotation', 'value'),
    [
        (units.Seconds, '3Hz'),
        (units.Hertz, '3ms'),
        (units.WholeHertz, '440.5Hz'),
        (units.WholeFramesPerSecond, '29.5fps'),
        (units.WholeBitsPerSecond, '1.5bps'),
        (units.WholeKilobitsPerSecond, '1bps'),
        (units.Pixels, '0.5px'),
        (units.Decibels, '3s'),
        (units.MusicalCents, '3Hz'),
        (units.Bytes, '2s'),
        (units.Bytes, '90degree'),
        (units.Bytes, '2radian'),
        (units.Seconds, '3m'),
        (units.WholeMilliseconds, '0.5ms'),
        (units.Bytes, '0.5byte'),
        (units.Megabytes, '1MiB'),
        (units.Seconds, 'junk'),
        (units.Seconds, '1 s/'),
        (units.Seconds, 'nan'),
        (units.Seconds, float('inf')),
        (units.Hertz, float('nan')),
        (units.Seconds, True),
    ],
)
def test_invalid_or_inexact_units_are_rejected(
    annotation: TypeForm[int | float], value: object
) -> None:
    with pytest.raises(ValidationError):
        TypeAdapter(annotation).validate_python(value)


def test_unit_spec_preserves_authored_value() -> None:
    spec = unit_spec(units.Seconds, 'TIME')
    result = spec.instance_from_str(['250ms'])
    assert result == 0.25
    assert spec.str_from_instance(result) == ['250ms']
    assert spec.str_from_instance(0.25) == ['0.25']


@pytest.mark.parametrize(
    ('value', 'unit', 'expected'),
    [
        ('1/3 ms', 'second', Fraction(1, 3000)),
        ('9007199254740993 frame', 'frame', Fraction(9007199254740993)),
        ('1000 millibeat', 'beat', Fraction(1)),
        ('1 turn', 'degree', Fraction(360)),
        ('2 semitone', 'musical_cent', Fraction(200)),
        ('-6 dB', 'decibel', Fraction(-6)),
        ('50%', 'dimensionless', Fraction(1, 2)),
    ],
)
def test_quantity_expressions_retain_exact_coordinates(
    value: str, unit: str, expected: Fraction
) -> None:
    assert units.magnitude(value, unit, exact=True) == expected


@pytest.mark.parametrize(
    ('value', 'unit'),
    [
        ('1 degree', 'dimensionless'),
        ('1 dB', 'dimensionless'),
        ('1 octave', 'dimensionless'),
        ('50%', 'radian'),
        ('50%', 'decibel'),
        ('1 rad/s', 'hertz'),
        ('120 bpm', 'hertz'),
        ('2**(1/2) s', 'second'),
    ],
)
def test_semantic_quantities_do_not_coerce_to_other_families(
    value: str, unit: str
) -> None:
    with pytest.raises(ValueError):
        units.magnitude(value, unit, exact=True)


@pytest.mark.parametrize(
    ('value', 'expected'),
    [('1 ms / 3', 'second'), ('1000 millibeat', 'beat'), ('1/3', None)],
)
def test_quantity_unit_uses_pint_expression_metadata(
    value: str, expected: str | None
) -> None:
    assert units.quantity_unit(value) == expected


class CliConfig(BaseModel, frozen=True):
    interval: Annotated[units.Seconds, unit_spec(units.Seconds, 'SECONDS')]


def test_tyro_parses_unit_spec() -> None:
    value = tyro.cli(CliConfig, args=['--interval', '250ms'])
    assert value.interval == 0.25
    assert units.collect_unit_provenance(value)['/interval'].authored == '250ms'


class Nested(BaseModel, frozen=True):
    delay: units.Seconds


class Config(BaseModel, frozen=True):
    interval: units.Milliseconds

    nested: Nested
    history: list[units.Seconds]


def test_unit_provenance_is_collected_by_field_path() -> None:
    value = Config(interval='250ms', nested=Nested(delay='1 min'), history=['1s', 2.0])
    assert units.collect_unit_provenance(value) == {
        '/interval': units.UnitProvenance(
            authored='250ms', normalized=250.0, canonical_unit='millisecond'
        ),
        '/nested/delay': units.UnitProvenance(
            authored='1 min', normalized=60.0, canonical_unit='second'
        ),
        '/history/0': units.UnitProvenance(
            authored='1s', normalized=1.0, canonical_unit='second'
        ),
    }


def test_unit_dumps_separate_runtime_and_authored_values() -> None:
    value = Config(interval='250ms', nested=Nested(delay='1 min'), history=['1s', 2.0])
    assert units.runtime_dump(value) == {
        'interval': 250.0,
        'nested': {'delay': 60.0},
        'history': [1.0, 2.0],
    }
    authored = {
        'interval': '250ms',
        'nested': {'delay': '1 min'},
        'history': ['1s', 2.0],
    }
    assert units.authored_dump(value) == authored
    assert units.revalidation_dump(value) == authored


def test_revalidation_preserves_provenance() -> None:
    value = Config(interval='250ms', nested=Nested(delay='1 min'), history=['1s', 2.0])
    rebuilt = Config.model_validate(units.revalidation_dump(value))
    assert units.collect_unit_provenance(rebuilt) == units.collect_unit_provenance(
        value
    )


def test_copy_preserves_and_arithmetic_drops_provenance() -> None:
    value = TypeAdapter(units.Seconds).validate_python('250ms')
    copied = TypeAdapter(units.Seconds).validate_python(value)
    assert hasattr(value, 'provenance') and hasattr(copied, 'provenance')
    assert copied.provenance == value.provenance
    assert type(value + 1) is float


@pytest.mark.parametrize(
    ('annotation', 'authored'),
    [(units.Seconds, '250ms'), (units.WholeHertz, '48kHz')],
)
def test_python_copies_preserve_quantity_and_authored_provenance(
    annotation: TypeForm[int | float], authored: str
) -> None:
    value = TypeAdapter(annotation).validate_python(authored)
    assert hasattr(value, 'provenance')
    for copied in [copy(value), deepcopy(value)]:
        assert hasattr(copied, 'provenance')
        assert copied == value
        assert copied.provenance == value.provenance
        assert copied is not value


def test_deep_model_copy_preserves_nested_authored_units() -> None:
    value = Config(interval='250ms', nested=Nested(delay='1 min'), history=['1s', 2.0])
    copied = value.model_copy(deep=True)
    assert units.authored_dump(copied) == units.authored_dump(value)
    assert units.runtime_dump(copied) == units.runtime_dump(value)
    assert copied.nested is not value.nested


@pytest.mark.parametrize(
    ('unit', 'authored', 'expected'),
    [
        ('second', '1/3 ms', '1/3000'),
        ('second', '0:00.1', '1/10'),
        ('hertz', '2.4kHz', '2400'),
        ('beat', '1/3 beat', '1/3'),
        ('1/beat', '2/beat', '2'),
        ('1/second', '3/s', '3'),
        ('beats_per_minute', '2 beat/s', '120'),
        ('beat / second', '90 bpm', '3/2'),
        ('tick', '9007199254740993 tick', '9007199254740993'),
        ('musical_cent', '1 semitone', '100'),
    ],
)
def test_exact_units_preserve_rational_magnitudes(
    unit: str, authored: str, expected: str
) -> None:
    from fractions import Fraction

    assert units.magnitude(authored, unit, exact=True) == Fraction(expected)


def test_unit_validator_keeps_strict_integer_constraints() -> None:
    annotation = Annotated[int, Field(strict=True), units.unit_validator('frame')]
    adapter = TypeAdapter(annotation)
    assert adapter.validate_python('2 frame') == 2
    for v in ['1.5 frame', 2.0, True]:
        with pytest.raises(ValidationError):
            adapter.validate_python(v)


def test_fresh_registry_has_unambiguous_units_without_redefinition_warnings(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Force initialization even when another test already populated the cache.
    monkeypatch.setattr(units, '_registry', units._registry.__wrapped__)
    with caplog.at_level('WARNING', logger='pint'):
        assert units.magnitude('160 bit_per_second', 'bit_per_second') == 160
        assert units.magnitude('30fps', 'frame_per_second') == 30
        assert units.magnitude('1kpx', 'pixel') == 1000
        assert units.magnitude('1baud', 'bit_per_second') == 1
        assert units.magnitude('1 foot_per_second', 'foot / second') == 1
        assert units.magnitude('96 css_pixel', 'inch') == 1
        assert units.magnitude('1 dot', 'pixel') == 1
    assert not [r for r in caplog.records if r.name.startswith('pint')]


CANONICAL_UNITS: dict[TypeForm[int | float], str] = {
    units.Seconds: 'second',
    units.Milliseconds: 'millisecond',
    units.WholeMilliseconds: 'millisecond',
    units.Hertz: 'hertz',
    units.WholeHertz: 'hertz',
    units.BitsPerSecond: 'bit_per_second',
    units.WholeBitsPerSecond: 'bit_per_second',
    units.WholeKilobitsPerSecond: 'kilobit_per_second',
    units.FramesPerSecond: 'frame_per_second',
    units.WholeFramesPerSecond: 'frame_per_second',
    units.Decibels: 'decibel',
    units.Pixels: 'pixel',
    units.MusicalCents: 'musical_cent',
    units.Bytes: 'byte',
    units.Megabytes: 'megabyte',
}
