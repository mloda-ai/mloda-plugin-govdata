"""Level 2 (recorded) and Level 3 (live) tests for the GovData reader."""

import hashlib
import inspect
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar, cast

import httpx
import pyarrow as pa
import pytest
import respx
from mloda.provider import FeatureSet, SourceMatch
from mloda.user import DataType, Feature, Options, mloda

from mloda_plugin_govdata.feature_groups.govdata.bundeswahlleiterin import (
    OPTION_WAHL_HEADER_ROWS,
    OPTION_WAHL_LABEL_COLUMNS,
    OPTION_WAHL_SKIPROWS,
    OPTION_WAHL_TEXT_COLUMNS,
    OPTION_WAHL_VALUE_TYPE,
    BundeswahlleiterinReader,
)
from mloda_plugin_govdata.feature_groups.govdata.core.locator import GovDataLocator
from mloda_plugin_govdata.feature_groups.govdata.core.parse import parse_german_csv
from mloda_plugin_govdata.feature_groups.govdata.core.provenance import FetchedPayload, Provenance
from mloda_plugin_govdata.feature_groups.govdata.feature import GovDataFeature
from mloda_plugin_govdata.feature_groups.govdata.population import StuttgartPopulationReader
from mloda_plugin_govdata.feature_groups.govdata.reader import BaseGovDataReader, GovDataReader
from mloda_plugin_govdata.feature_groups.govdata.uba import OPTION_UBA_LANG, UbaAirReader, uba_measures_url

SLUG = "einwohner-nach-altersgruppen-und-stadtbezirken"
PACKAGE_SHOW = "https://ckan.govdata.de/api/3/action/package_show"
KERG_URL = "https://www.bundeswahlleiterin.de/bundestagswahlen/2025/ergebnisse/opendata/btw25/csv/kerg.csv"
KERG_MEASURE = "Wahlberechtigte Erststimmen Endgültig"
BERLIN_URL = "https://www.wahlen-berlin.de/wahlen/BE2023/AFSPRAES/agh/Datenexport_AGH2023_Zweitstimme_W_BE.csv"
# The wahlen-berlin.de Datenexport geometry: no preamble, one header row, 12 label
# columns (Adresse..Zeit), then vote counts and German-decimal percentage columns.
BERLIN_OPTIONS: dict[str, Any] = {
    BundeswahlleiterinReader.__name__: BERLIN_URL,
    OPTION_WAHL_SKIPROWS: 0,
    OPTION_WAHL_HEADER_ROWS: 1,
    OPTION_WAHL_LABEL_COLUMNS: 12,
    OPTION_WAHL_VALUE_TYPE: "float",
}
KERG2_URL = "https://www.bundeswahlleiterin.de/bundestagswahlen/2025/ergebnisse/opendata/btw25/csv/kerg2.csv"
# kerg2.csv layout: long format with two trailing text columns.
KERG2_OPTIONS: dict[str, Any] = {
    BundeswahlleiterinReader.__name__: KERG2_URL,
    OPTION_WAHL_SKIPROWS: 9,
    OPTION_WAHL_HEADER_ROWS: 1,
    OPTION_WAHL_LABEL_COLUMNS: 11,
    OPTION_WAHL_VALUE_TYPE: "float",
    OPTION_WAHL_TEXT_COLUMNS: ["Bemerkung", "Gewählt"],
}


def _mock_population_endpoints(fixtures_dir: Path) -> None:
    package_show = (fixtures_dir / "package_show.json").read_text(encoding="utf-8")
    csv_bytes = (fixtures_dir / "population_sample.csv").read_bytes()
    distribution_url = json.loads(package_show)["result"]["resources"][0]["url"]
    respx.get(PACKAGE_SHOW).mock(return_value=httpx.Response(200, text=package_show))
    respx.get(distribution_url).mock(return_value=httpx.Response(200, content=csv_bytes, headers={"ETag": '"v1"'}))


def _match(reader: type[BaseGovDataReader[Any]], value: object) -> SourceMatch:
    """The source a reader finds for one pointer value."""
    [match] = reader.find_sources(reader.CLAIM_ROUTES[0], "a", Options({reader.__name__: value}), None)
    return match


@dataclass(frozen=True)
class _FakeLocator:
    """Throwaway second locator type; proves the reader is generic over its locator."""

    code: str

    def describe(self) -> str:
        return f"fake:{self.code}"

    @classmethod
    def coerce(cls, value: object) -> "_FakeLocator | None":
        return cls(value) if isinstance(value, str) and value else None


class FakeReader(BaseGovDataReader[_FakeLocator]):
    """Reads from a locator the base class knows nothing about, proving _fetch is a real seam."""

    seen_fetches: ClassVar[list[tuple[_FakeLocator, Options | None]]] = []

    @classmethod
    def locator_type(cls) -> type[_FakeLocator]:
        return _FakeLocator

    @classmethod
    def _fetch(cls, locator: _FakeLocator, *, options: Options | None = None) -> FetchedPayload:
        cls.seen_fetches.append((locator, options))
        path = Path(cls.cache_dir) / f"{locator.code}.csv"
        path.write_text("a;b\n1;2\n", encoding="utf-8")
        return FetchedPayload(
            path=path,
            sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
            retrieved_at=datetime.now(UTC),
            provenance=Provenance(source="fake", url=locator.describe()),
        )

    @classmethod
    def _parse(cls, path: Path, locator: _FakeLocator, *, options: Options | None = None) -> pa.Table:
        return parse_german_csv(path, None)


def test_govdata_feature_is_the_abstract_root() -> None:
    assert inspect.isabstract(GovDataFeature)
    assert inspect.isabstract(BaseGovDataReader)
    assert issubclass(BaseGovDataReader, GovDataFeature)


def test_class_options_key_normalizes_to_reader_name() -> None:
    options = Options(cast(dict[str, Any], {GovDataReader: SLUG}))
    assert options.get(GovDataReader.__name__) == SLUG


@respx.mock
def test_load_data_level2(fixtures_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(StuttgartPopulationReader, "cache_dir", str(tmp_path))
    package_show = (fixtures_dir / "package_show.json").read_text(encoding="utf-8")
    csv_bytes = (fixtures_dir / "population_sample.csv").read_bytes()
    distribution_url = json.loads(package_show)["result"]["resources"][0]["url"]

    respx.get(PACKAGE_SHOW).mock(return_value=httpx.Response(200, text=package_show))
    respx.get(distribution_url).mock(return_value=httpx.Response(200, content=csv_bytes, headers={"ETag": '"v1"'}))

    result = mloda.run_all(
        [
            Feature("Einwohner", options={StuttgartPopulationReader.__name__: SLUG}),
            Feature("Stadtbezirk", options={StuttgartPopulationReader.__name__: SLUG}),
        ],
        compute_frameworks=["PyArrowTable"],
    )
    table = result[0]
    assert set(table.schema.names) == {"Einwohner", "Stadtbezirk"}
    assert table.num_rows == 1000
    assert table.schema.field("Einwohner").type == pa.int64()
    # RunResult.plan: the resolved execution steps name our group and framework.
    compute_steps = [step for step in result.plan if step.step_kind == "compute"]
    assert [step.feature_group_name for step in compute_steps] == ["StuttgartPopulationReader"]
    assert compute_steps[0].compute_framework_name == "PyArrowTable"
    assert set(compute_steps[0].requested_feature_names) == {"Einwohner", "Stadtbezirk"}


@respx.mock
def test_resolves_without_explicit_compute_framework(
    fixtures_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The readers must not collide with mloda's own source groups, so a run_all call with no compute_frameworks
    # pin still resolves to one group; the GovDataReader pointer stays with GovDataReader, not its Stuttgart subclass.
    monkeypatch.setattr(GovDataReader, "cache_dir", str(tmp_path))
    package_show = (fixtures_dir / "package_show.json").read_text(encoding="utf-8")
    csv_bytes = (fixtures_dir / "population_sample.csv").read_bytes()
    distribution_url = json.loads(package_show)["result"]["resources"][0]["url"]
    respx.get(PACKAGE_SHOW).mock(return_value=httpx.Response(200, text=package_show))
    respx.get(distribution_url).mock(return_value=httpx.Response(200, content=csv_bytes, headers={"ETag": '"v1"'}))

    result = mloda.run_all([Feature("Einwohner", options={GovDataReader.__name__: SLUG})])
    assert len(result[0]) == 1000
    assert [step.feature_group_name for step in result.plan if step.step_kind == "compute"] == ["GovDataReader"]


@pytest.mark.live
def test_live_end_to_end() -> None:
    result = mloda.run_all(
        [Feature("Einwohner", options={StuttgartPopulationReader.__name__: SLUG})],
        compute_frameworks=["PyArrowTable"],
    )
    table = result[0]
    assert table.num_rows > 20_000
    assert table.schema.field("Einwohner").type == pa.int64()


@respx.mock
def test_elections_reader_level2(fixtures_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(BundeswahlleiterinReader, "cache_dir", str(tmp_path))
    kerg_bytes = (fixtures_dir / "kerg_sample.csv").read_bytes()
    respx.get(KERG_URL).mock(return_value=httpx.Response(200, content=kerg_bytes, headers={"ETag": '"k1"'}))
    result = mloda.run_all(
        [
            Feature("Gebiet", options={BundeswahlleiterinReader.__name__: KERG_URL}),
            Feature(KERG_MEASURE, options={BundeswahlleiterinReader.__name__: KERG_URL}),
        ],
        compute_frameworks=["PyArrowTable"],
    )
    table = result[0]
    assert set(table.schema.names) == {"Gebiet", KERG_MEASURE}
    assert table.num_rows == 31  # 15 Wahlkreis rows plus all 16 Land rows
    assert table.column("Gebiet").to_pylist()[0] == "Flensburg – Schleswig"
    assert table.schema.field(KERG_MEASURE).type == pa.int64()


@pytest.mark.live
def test_elections_live_end_to_end() -> None:
    result = mloda.run_all(
        [Feature("Gebiet", options={BundeswahlleiterinReader.__name__: KERG_URL})],
        compute_frameworks=["PyArrowTable"],
    )
    table = result[0]
    assert table.num_rows > 300
    assert table.column("Gebiet").to_pylist()[-1] == "Bundesgebiet"


def test_berlin_url_is_a_direct_distribution() -> None:
    locator = GovDataLocator.from_string(BERLIN_URL)
    assert locator.distribution_url == BERLIN_URL
    assert locator.dataset_id is None


@respx.mock
def test_berlin_wahl_reader_level2(fixtures_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The Berlin single-header export needs no code change: only geometry options.
    monkeypatch.setattr(BundeswahlleiterinReader, "cache_dir", str(tmp_path))
    berlin_bytes = (fixtures_dir / "berlin_wahl_sample.csv").read_bytes()
    respx.get(BERLIN_URL).mock(return_value=httpx.Response(200, content=berlin_bytes, headers={"ETag": '"b1"'}))
    result = mloda.run_all(
        [
            Feature("Bezirksname", options=dict(BERLIN_OPTIONS)),
            Feature("Gueltig", options=dict(BERLIN_OPTIONS)),
            Feature("P02", options=dict(BERLIN_OPTIONS)),
        ],
        compute_frameworks=["PyArrowTable"],
    )
    table = result[0]
    assert set(table.schema.names) == {"Bezirksname", "Gueltig", "P02"}
    assert table.num_rows == 12
    assert table.column("Bezirksname").to_pylist()[0] == "Mitte"
    assert table.schema.field("Gueltig").type == pa.float64()
    assert table.column("Gueltig").to_pylist()[0] == 428.0
    assert table.column("P02").to_pylist()[0] == 102.0


@respx.mock
def test_kerg2_text_columns_level2(fixtures_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(BundeswahlleiterinReader, "cache_dir", str(tmp_path))
    kerg2_bytes = (fixtures_dir / "kerg2_sample.csv").read_bytes()
    respx.get(KERG2_URL).mock(return_value=httpx.Response(200, content=kerg2_bytes, headers={"ETag": '"k2"'}))
    result = mloda.run_all(
        [Feature("Gewählt", options=dict(KERG2_OPTIONS)), Feature("Anzahl", options=dict(KERG2_OPTIONS))],
        compute_frameworks=["PyArrowTable"],
    )
    table = result[0]
    assert table.schema.field("Gewählt").type == pa.string()
    assert table.schema.field("Anzahl").type == pa.float64()
    assert {"–", "CDU"} <= set(table.column("Gewählt").to_pylist())
    assert table.column("Anzahl").to_pylist()[0] == 60510631.0


@respx.mock
def test_geometry_options_default_to_btw25(fixtures_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(BundeswahlleiterinReader, "cache_dir", str(tmp_path))
    kerg_bytes = (fixtures_dir / "kerg_sample.csv").read_bytes()
    respx.get(KERG_URL).mock(return_value=httpx.Response(200, content=kerg_bytes, headers={"ETag": '"k1"'}))
    explicit_btw25: dict[str, Any] = {
        BundeswahlleiterinReader.__name__: KERG_URL,
        OPTION_WAHL_SKIPROWS: 5,
        OPTION_WAHL_HEADER_ROWS: 3,
        OPTION_WAHL_LABEL_COLUMNS: 4,
        OPTION_WAHL_VALUE_TYPE: "integer",
    }
    defaulted = mloda.run_all(
        [Feature("Gebiet", options={BundeswahlleiterinReader.__name__: KERG_URL})],
        compute_frameworks=["PyArrowTable"],
    )[0]
    explicit = mloda.run_all(
        [Feature("Gebiet", options=explicit_btw25)],
        compute_frameworks=["PyArrowTable"],
    )[0]
    assert defaulted.equals(explicit)


def test_text_columns_takes_a_bare_name(fixtures_dir: Path) -> None:
    locator = GovDataLocator.from_string(KERG2_URL)
    options = Options({**KERG2_OPTIONS, OPTION_WAHL_TEXT_COLUMNS: "Gewählt"})
    table = BundeswahlleiterinReader._parse(fixtures_dir / "kerg2_sample.csv", locator, options=options)
    assert table.schema.field("Gewählt").type == pa.string()


def test_bad_geometry_option_raises(fixtures_dir: Path) -> None:
    locator = GovDataLocator.from_string(KERG_URL)
    options = Options({OPTION_WAHL_SKIPROWS: "five"})
    with pytest.raises(ValueError):
        BundeswahlleiterinReader._parse(fixtures_dir / "kerg_sample.csv", locator, options=options)


@pytest.mark.parametrize(
    ("bad_option", "bad_value"),
    [
        (OPTION_WAHL_SKIPROWS, -1),
        (OPTION_WAHL_HEADER_ROWS, 0),
        (OPTION_WAHL_LABEL_COLUMNS, -1),
        (OPTION_WAHL_VALUE_TYPE, "not-a-column-type"),
        (OPTION_WAHL_TEXT_COLUMNS, ""),
        (OPTION_WAHL_TEXT_COLUMNS, ["Gewählt", ""]),
    ],
)
@respx.mock
def test_invalid_geometry_option_rejected_before_any_network_call(bad_option: str, bad_value: Any) -> None:
    with pytest.raises(ValueError, match=rf"BundeswahlleiterinReader \(option value\).*'{bad_option}'"):
        mloda.run_all(
            [Feature("Gebiet", options={BundeswahlleiterinReader.__name__: KERG_URL, bad_option: bad_value})],
            compute_frameworks=["PyArrowTable"],
        )


@pytest.mark.parametrize(
    ("collection_option", "collection_value"),
    [
        (OPTION_WAHL_SKIPROWS, [5, 6]),
        (OPTION_WAHL_HEADER_ROWS, [3, 4]),
        (OPTION_WAHL_LABEL_COLUMNS, [4, 5]),
        (OPTION_WAHL_VALUE_TYPE, ["integer", "float"]),
    ],
)
@respx.mock
def test_geometry_collection_value_rejected_before_any_network_call(
    collection_option: str, collection_value: list[Any]
) -> None:
    # Each element is valid alone; the single-value guard refuses the list at match time anyway.
    options = {BundeswahlleiterinReader.__name__: KERG_URL, collection_option: collection_value}
    with pytest.raises(ValueError, match=f"option '{collection_option}' must be a single value, got list"):
        mloda.run_all([Feature("Gebiet", options=options)], compute_frameworks=["PyArrowTable"])


@pytest.mark.live
@pytest.mark.parametrize(
    "url",
    [
        BERLIN_URL,
        "https://www.wahlen-berlin.de/wahlen/EU2024/AFSPRAES/Datenexport_EUROPAWAHL2024_Stimme_W_BE.csv",
        "https://www.wahlen-berlin.de/wahlen/BU2025/afspraes/Datenexport_BUNDESTAGSWAHL2025_Zweitstimme_W_BE.csv",
        "https://www.wahlen-berlin.de/wahlen/BE2026/AFSPRAES/agh/Datenexport_AGH2026_Zweitstimme_W_BE.csv",
    ],
)
def test_berlin_wahl_live_end_to_end(url: str) -> None:
    # One layout reads every Berlin election; only the URL differs.
    options = {**BERLIN_OPTIONS, BundeswahlleiterinReader.__name__: url}
    result = mloda.run_all(
        [Feature("Bezirksname", options=options), Feature("Gueltig", options=options)],
        compute_frameworks=["PyArrowTable"],
    )
    table = result[0]
    assert table.num_rows > 3000
    assert "Mitte" in table.column("Bezirksname").to_pylist()


@respx.mock
def test_peek_population_level2(fixtures_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(StuttgartPopulationReader, "cache_dir", str(tmp_path))
    _mock_population_endpoints(fixtures_dir)
    assert StuttgartPopulationReader.peek(SLUG) == {
        "Stichtag": "date32[day]",
        "Stadtbezirk": "string",
        "Alter in 10 Gruppen": "string",
        "Einwohner": "int64",
    }


@respx.mock
def test_generic_reader_reads_unknown_dataset_as_strings(
    fixtures_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The generic reader carries no dataset schema; every column comes back as a string.
    monkeypatch.setattr(GovDataReader, "cache_dir", str(tmp_path))
    _mock_population_endpoints(fixtures_dir)
    assert GovDataReader.peek(SLUG) == {
        "Stichtag": "string",
        "Stadtbezirk": "string",
        "Alter in 10 Gruppen": "string",
        "Einwohner": "string",
    }


@respx.mock
def test_peek_elections_level2(fixtures_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(BundeswahlleiterinReader, "cache_dir", str(tmp_path))
    kerg_bytes = (fixtures_dir / "kerg_sample.csv").read_bytes()
    respx.get(KERG_URL).mock(return_value=httpx.Response(200, content=kerg_bytes, headers={"ETag": '"k1"'}))
    assert BundeswahlleiterinReader.retrieval(KERG_URL) is None
    columns = BundeswahlleiterinReader.peek(KERG_URL)
    assert columns["Gebiet"] == "string"
    assert columns[KERG_MEASURE] == "int64"
    record = BundeswahlleiterinReader.retrieval(KERG_URL)
    assert respx.calls.call_count == 1
    assert record is not None
    assert (
        record.sha256 == hashlib.sha256(kerg_bytes).hexdigest() == hashlib.sha256(record.path.read_bytes()).hexdigest()
    )
    assert (record.provenance.source, record.provenance.url) == ("url", KERG_URL)
    assert record.provenance.license == BundeswahlleiterinReader.LICENSE


@pytest.mark.parametrize(
    ("url", "fixture", "options", "text_column", "value_column"),
    [
        (KERG2_URL, "kerg2_sample.csv", KERG2_OPTIONS, "Gewählt", "Anzahl"),
        (BERLIN_URL, "berlin_wahl_sample.csv", BERLIN_OPTIONS, "Bezirksname", "Gueltig"),
    ],
)
@respx.mock
def test_peek_and_describe_columns_read_with_the_layout_options(
    url: str,
    fixture: str,
    options: dict[str, Any],
    text_column: str,
    value_column: str,
    fixtures_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(BundeswahlleiterinReader, "cache_dir", str(tmp_path))
    payload = (fixtures_dir / fixture).read_bytes()
    respx.get(url).mock(return_value=httpx.Response(200, content=payload, headers={"ETag": '"l1"'}))
    columns = BundeswahlleiterinReader.peek(url, options=options)
    assert (columns[text_column], columns[value_column]) == ("string", "double")
    session = mloda.prepare([Feature(value_column, options=dict(options))], compute_frameworks=["PyArrowTable"])
    [step] = [s for s in session.resolved_plan() if s.feature_group_name == BundeswahlleiterinReader.__name__]
    assert step.data_access_identity == url
    described = session.describe_columns(step)
    assert (described[text_column], described[value_column]) == (DataType.STRING, DataType.DOUBLE)


@pytest.mark.parametrize("bad_value", [-1, [5, 9]])
@respx.mock
def test_peek_validates_the_layout_options_before_any_network_call(bad_value: Any) -> None:
    with pytest.raises(ValueError, match=OPTION_WAHL_SKIPROWS):
        BundeswahlleiterinReader.peek(KERG_URL, options={OPTION_WAHL_SKIPROWS: bad_value})


@respx.mock
def test_peek_uba_level2(fixtures_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(UbaAirReader, "cache_dir", str(tmp_path))
    url = uba_measures_url(station=143, component=3, scope=2, date_from="2025-01-01", date_to="2025-01-01")
    payload = (fixtures_dir / "uba_measures.json").read_bytes()
    respx.get(url).mock(return_value=httpx.Response(200, content=payload, headers={"ETag": '"u1"'}))
    columns = UbaAirReader.peek(url, options={OPTION_UBA_LANG: "en"})  # required query keys need not be passed
    assert columns["station_id"] == "int64"
    assert columns["value"] == "double"


def test_peek_rejects_unusable_data_access() -> None:
    with pytest.raises(ValueError, match="cannot handle data access"):
        GovDataReader.peek(123)


@respx.mock
def test_describe_columns_types_what_peek_lists(
    fixtures_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(StuttgartPopulationReader, "cache_dir", str(tmp_path))
    _mock_population_endpoints(fixtures_dir)
    assert StuttgartPopulationReader.describe_columns(_match(StuttgartPopulationReader, SLUG)) == {
        "Stichtag": DataType.DATE,
        "Stadtbezirk": DataType.STRING,
        "Alter in 10 Gruppen": DataType.STRING,
        "Einwohner": DataType.INT64,
    }


@pytest.mark.parametrize(
    ("reader", "value", "identity"),
    [
        (GovDataReader, GovDataLocator(dataset_id=SLUG), SLUG),
        (BundeswahlleiterinReader, GovDataLocator.from_string(KERG_URL), KERG_URL),
        (
            GovDataReader,
            GovDataLocator(distribution_url="https://u:p@example.org/a.csv?token=t#f"),
            "https://example.org/a.csv",
        ),
        (FakeReader, _FakeLocator("x"), "fake:x"),
    ],
)
def test_data_access_identity_names_the_dataset_never_a_url_query(
    reader: type[BaseGovDataReader[Any]], value: object, identity: str
) -> None:
    assert reader.data_access_identity(_match(reader, value)) == identity


def test_sources_keep_the_full_selection() -> None:
    # Two query windows share an identity label but must stay two sources.
    first = _match(GovDataReader, "https://example.org/a.csv?year=2024")
    second = _match(GovDataReader, "https://example.org/a.csv?year=2025")
    assert first != second
    assert GovDataReader.data_access_identity(first) == GovDataReader.data_access_identity(second)


@pytest.mark.parametrize(
    ("reader", "declared"),
    [
        (GovDataReader, {}),  # the CKAN license is only known after discovery
        (BundeswahlleiterinReader, {}),  # reads any election CSV, not one publisher's
        (StuttgartPopulationReader, {"license": "CC-BY-4.0"}),
        (UbaAirReader, {"license": "LicenseRef-UBA-EGovG-12a"}),
        (FakeReader, {}),
    ],
)
def test_declared_license_is_the_same_at_plan_and_load_time(
    reader: type[BaseGovDataReader[Any]], declared: dict[str, str]
) -> None:
    assert reader.declared_attributes(None) == declared
    assert reader.declared_attributes(FeatureSet()) == declared


def test_a_required_license_refuses_a_reader_that_declares_none() -> None:
    feature = Feature(
        "Einwohner", options={GovDataReader.__name__: SLUG}, required_declarations={"license": "CC-BY-4.0"}
    )
    with pytest.raises(ValueError, match="requires declared 'license'; GovDataReader declares none"):
        mloda.explain([feature], compute_frameworks=["PyArrowTable"])


@pytest.mark.parametrize(
    "reader", [GovDataReader, StuttgartPopulationReader, BundeswahlleiterinReader, UbaAirReader, FakeReader]
)
def test_readers_are_concrete_source_groups_answering_to_their_own_name(reader: type[BaseGovDataReader[Any]]) -> None:
    # Own name only: a parent's pointer (GovDataReader) must not route to a subclass (StuttgartPopulationReader).
    assert not inspect.isabstract(reader)
    assert reader.pointer_keys() == (reader.__name__,)


@respx.mock
def test_unknown_feature_names_available_columns(
    fixtures_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(GovDataReader, "cache_dir", str(tmp_path))
    _mock_population_endpoints(fixtures_dir)
    features = FeatureSet([Feature("Einwohner_"), Feature("Stadtbezirk")])
    with pytest.raises(ValueError) as excinfo:
        GovDataReader.load_neutral(_match(GovDataReader, SLUG), features)
    message = str(excinfo.value)
    assert "Unknown feature(s) 'Einwohner_'" in message
    assert "Available: Alter in 10 Gruppen, Einwohner, Stadtbezirk, Stichtag." in message
    assert "Did you mean 'Einwohner' instead of 'Einwohner_'?" in message


@respx.mock
def test_unknown_feature_suggestion_only_for_close_matches(
    fixtures_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(GovDataReader, "cache_dir", str(tmp_path))
    _mock_population_endpoints(fixtures_dir)
    features = FeatureSet([Feature("Einwohner_"), Feature("zzzzz")])
    with pytest.raises(ValueError) as excinfo:
        GovDataReader.load_neutral(_match(GovDataReader, SLUG), features)
    message = str(excinfo.value)
    assert "Unknown feature(s) 'Einwohner_', 'zzzzz'" in message
    assert message.count("Did you mean") == 1  # no suggestion for 'zzzzz'
    assert "Did you mean 'Einwohner' instead of 'Einwohner_'?" in message


def test_fake_reader_option_never_yields_govdata_locator() -> None:
    fake_locator = FakeReader._source_locator("x", "a", Options({}))
    assert fake_locator == _FakeLocator("x")
    assert not isinstance(fake_locator, GovDataLocator)
    assert FakeReader._coerce_locator("x") == _FakeLocator("x")
    assert FakeReader._source_locator(123, "a", Options({})) is None
    assert isinstance(GovDataReader._source_locator("x", "a", Options({})), GovDataLocator)
    assert FakeReader._source_locator(_FakeLocator("x"), "a", Options({})) == _FakeLocator("x")
    assert FakeReader._coerce_locator(_FakeLocator("x")) == _FakeLocator("x")


@respx.mock
def test_fake_reader_end_to_end_makes_no_http_calls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(FakeReader, "cache_dir", str(tmp_path))
    FakeReader.seen_fetches.clear()
    result = mloda.run_all(
        [Feature("a", options={FakeReader.__name__: "x"})],
        compute_frameworks=["PyArrowTable"],
    )
    table = result[0]
    assert table.column("a").to_pylist() == ["1"]
    assert respx.calls.call_count == 0
    [(locator, options)] = FakeReader.seen_fetches
    assert locator == _FakeLocator("x")
    assert options is not None
    assert options.get(FakeReader.__name__) == "x"


@respx.mock
def test_unknown_feature_message_uses_locator_describe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(FakeReader, "cache_dir", str(tmp_path))
    features = FeatureSet([Feature("zz")])
    with pytest.raises(ValueError) as excinfo:
        FakeReader.load_neutral(_match(FakeReader, "x"), features)
    message = str(excinfo.value)
    assert "'fake:x'" in message
    assert "Available: a, b." in message


def test_base_reader_declines_unusable_data_access() -> None:
    assert BaseGovDataReader._source_locator(object(), "a", Options({})) is None
    assert isinstance(BaseGovDataReader._source_locator(SLUG, "a", Options({})), GovDataLocator)
    assert GovDataReader.find_sources(GovDataReader.CLAIM_ROUTES[0], "a", Options({"other": SLUG}), None) == []
    for reader, value in ((GovDataReader, SLUG), (UbaAirReader, True)):  # UBA's _source_locator skips super
        configured = Options({reader.__name__: value, "in_features": "x"})
        assert _match(reader, value)
        assert reader.find_sources(reader.CLAIM_ROUTES[0], "a", configured, None) == []


@respx.mock
def test_fetch_returns_payload_with_provenance(
    fixtures_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(GovDataReader, "cache_dir", str(tmp_path))
    _mock_population_endpoints(fixtures_dir)
    payload = GovDataReader._fetch(GovDataLocator(dataset_id=SLUG))
    assert payload.path.exists()
    assert payload.sha256 == hashlib.sha256(payload.path.read_bytes()).hexdigest()
    assert payload.provenance.source == "ckan"
    assert payload.provenance.license == "CC-BY-4.0" == StuttgartPopulationReader.LICENSE
    assert payload.provenance.dataset is not None
    assert payload.retrieved_at.tzinfo is not None


@respx.mock
def test_fetch_refuses_a_ckan_license_the_reader_does_not_declare(fixtures_dir: Path) -> None:
    record = json.loads((fixtures_dir / "package_show.json").read_text(encoding="utf-8"))
    record["result"]["resources"][0]["license"] = "http://dcat-ap.de/def/licenses/dl-by-de/2.0"
    respx.get(PACKAGE_SHOW).mock(return_value=httpx.Response(200, json=record))
    download = respx.get(record["result"]["resources"][0]["url"])
    with pytest.raises(ValueError, match="declares license 'CC-BY-4.0'.*'DL-DE-BY-2.0'"):
        StuttgartPopulationReader._fetch(GovDataLocator(dataset_id=SLUG))
    assert not download.called  # refused before the download


@respx.mock
def test_fetch_and_retrieval_refuse_what_they_cannot_read() -> None:
    with pytest.raises(NotImplementedError):
        BaseGovDataReader._fetch(_FakeLocator("x"))
    with pytest.raises(NotImplementedError):
        FakeReader.retrieval("x")
    with pytest.raises(ValueError, match="needs a distribution URL"):
        GovDataReader.retrieval(SLUG)
    assert respx.calls.call_count == 0
