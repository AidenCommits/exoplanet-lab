"""Acceptance tests for pipeline step 1, detrend (spec 3.1, decisions 28 and 30).

These test results, not a method. Thresholds are in units of σ, the white noise per point: a
leftover detrending error of x·σ grows the total scatter by √(1 + x²), so 0.3σ adds 4 % and
1σ adds 41 %. Every threshold was measured on these exact seeds with two reference methods (a
0.75 d running median and a 0.75 d robust local quadratic), so each is reachable by some
method; the numbers quoted below come from those measurements.

The detrend contract (decision 30) is ``detrend(time, flux, flux_err, use, settings)``
returning ``(trend, flux, flux_err)``; ``use`` True marks points that may shape the trend.
"""

from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
import pytest
from astropy.timeseries import BoxLeastSquares
from scenario_library import ScenarioLibrary

from exoplanet_lab.generator.scenario import Scenario, in_transit_mask
from exoplanet_lab.generator.settings import Preset, ScenarioType, TrapKind
from exoplanet_lab.lightcurve import BoolArray, FloatArray
from exoplanet_lab.pipeline.detrend import detrend
from exoplanet_lab.pipeline.settings import DetrendSettings

DetrendFunction = Callable[
    [FloatArray, FloatArray, FloatArray, BoolArray, DetrendSettings],
    tuple[FloatArray, FloatArray, FloatArray],
]
_detrend: DetrendFunction = detrend
"""The owner's function, seen through the decision 30 contract. Once ``detrend`` has type
hints, mypy checks here that they match the contract."""

SETTINGS = DetrendSettings()
PLANET = ScenarioType.PLANET

# --- thresholds ----------------------------------------------------------------------------

TWIN_RMS_MAX = 0.3
"""Largest RMS of (detrended spotted − spot-free twin), in σ. Robust quadratic: ≤ 0.10."""
TWIN_RMS_MAX_FAST_ROTATOR = 0.5
"""The same limit for stars rotating faster than ``FAST_ROTATION_DAYS``."""
FAST_ROTATION_DAYS = 3.0
NO_HARM_RMS_MAX = 0.15
"""Largest RMS change detrending may make to a spot-free star, in σ. References: 0.05–0.10."""
NO_HARM_STD_RATIO = (0.98, 1.02)
"""Allowed out-of-transit scatter ratio, detrended ÷ raw. References: 0.997–1.001."""
EDGE_MAX = 1.0
"""Largest detrending error near a gap edge or sector end, in σ. Robust quadratic: ≤ 0.58."""
MAX_Z = 4.0
"""Largest dip error, in standard errors (as in the generator's recovery tests)."""
UNMASKED_DIP_LOSS = 0.10
"""Without a mask, the dip may alternatively be within this fraction of the true dip."""
MEDIAN_TOLERANCE = 1e-3
"""Largest |median(detrended flux) − 1|. References: ≤ 2e-5."""
ERROR_TOLERANCE = 0.05
"""Largest relative change of each flux error (the trend stays within ~2 % of 1)."""
GAP_MIN_DAYS = 0.01
"""A jump between time stamps longer than this (7 cadences) is a gap."""

# --- scenarios -----------------------------------------------------------------------------

EASY_PLANETS = ScenarioLibrary.seeds(Preset.EASY, 8, scenario_type=PLANET)
MEDIUM_PLANETS = ScenarioLibrary.seeds(Preset.MEDIUM, 8, scenario_type=PLANET)
HARD_PLANETS = ScenarioLibrary.seeds(Preset.HARD, 8, scenario_type=PLANET)
SPOTTED_TWINS = [(Preset.MEDIUM, s) for s in MEDIUM_PLANETS] + [
    (Preset.HARD, s) for s in HARD_PLANETS
]
QUIET_STARS = [
    (preset, seed)
    for preset in (Preset.MEDIUM, Preset.HARD)
    for kind in (ScenarioType.PLANET, ScenarioType.NO_PLANET)
    for seed in ScenarioLibrary.seeds(preset, 3, scenario_type=kind)
]
SHAPE_CASES = [
    pytest.param(Preset.EASY, EASY_PLANETS[0], id="easy-planet"),
    pytest.param(Preset.MEDIUM, MEDIUM_PLANETS[0], id="medium-planet"),
    pytest.param(Preset.HARD, HARD_PLANETS[0], id="hard-planet"),
    pytest.param(
        Preset.MEDIUM,
        ScenarioLibrary.seeds(Preset.MEDIUM, 1, scenario_type=ScenarioType.NO_PLANET)[0],
        id="medium-no-planet",
    ),
    pytest.param(
        Preset.TRAP,
        ScenarioLibrary.seeds(Preset.TRAP, 1, trap_kinds={TrapKind.CLASSIC_EB})[0],
        id="classic-eb",
    ),
]


def ids(cases: list[tuple[Preset, int]]) -> list[str]:
    return [f"{preset.value}-{seed}" for preset, seed in cases]


# --- helpers -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Detrended:
    """The three arrays the detrend contract returns."""

    trend: FloatArray
    flux: FloatArray
    flux_err: FloatArray


def run_detrend(
    time: FloatArray,
    flux: FloatArray,
    flux_err: FloatArray,
    use: BoolArray | None = None,
    settings: DetrendSettings = SETTINGS,
) -> Detrended:
    """Call the owner's detrend on copies, so a function that edits its input can't corrupt
    the shared scenario cache. ``use=None`` means every point may shape the trend."""
    if use is None:
        use = np.ones(time.size, dtype=bool)
    trend, detrended, errors = _detrend(
        time.copy(), flux.copy(), flux_err.copy(), use.copy(), settings
    )
    return Detrended(
        trend=np.asarray(trend, dtype=np.float64),
        flux=np.asarray(detrended, dtype=np.float64),
        flux_err=np.asarray(errors, dtype=np.float64),
    )


class DetrendRuns:
    """Detrends library scenarios once each and remembers the result."""

    def __init__(self, library: ScenarioLibrary) -> None:
        self.library = library
        self._cache: dict[tuple[Preset, int, bool, bool], tuple[Scenario, Detrended]] = {}

    def get(
        self, preset: Preset, seed: int, *, spots: bool = True, mask_transits: bool = False
    ) -> tuple[Scenario, Detrended]:
        """The scenario and its detrended arrays; optionally with the true transits unused."""
        key = (preset, seed, spots, mask_transits)
        if key not in self._cache:
            scenario = self.library.get(preset, seed, spots=spots)
            use = ~transit_window(scenario, 1.5) if mask_transits else None
            result = run_detrend(scenario.time, scenario.flux, scenario.flux_err, use)
            self._cache[key] = (scenario, result)
        return self._cache[key]


@pytest.fixture(scope="module")
def runs(library: ScenarioLibrary) -> DetrendRuns:
    return DetrendRuns(library)


def sigma(scenario: Scenario) -> float:
    """White noise per point, in relative flux."""
    return float(np.median(scenario.flux_err))


def transit_window(scenario: Scenario, duration_fraction: float = 1.0) -> BoolArray:
    """Points within ``duration_fraction`` of the true transit windows; all False without a
    planet."""
    planet = scenario.answer_key.planet
    if planet is None:
        return np.zeros(scenario.time.size, dtype=bool)
    return in_transit_mask(
        scenario.time,
        period_days=planet.period_days,
        t0_days=planet.t0_days,
        duration_days=planet.duration_days * duration_fraction,
    )


def dip_error(scenario: Scenario, flux: FloatArray) -> tuple[float, float, float]:
    """(measured − true) mean dip at the true ephemeris, the true dip, and its standard
    error."""
    inside = transit_window(scenario)
    outside = ~transit_window(scenario, 1.5)
    measured = flux[outside].mean() - flux[inside].mean()
    true = scenario.model_flux[outside].mean() - scenario.model_flux[inside].mean()
    error = sigma(scenario) * np.sqrt(1 / inside.sum() + 1 / outside.sum())
    return float(measured - true), float(true), float(error)


def near_edges(time: FloatArray, distance: float) -> BoolArray:
    """Points within ``distance`` days of a sector end or a gap edge."""
    jumps = np.flatnonzero(np.diff(time) > GAP_MIN_DAYS)
    edges = np.concatenate([time[[0, -1]], time[jumps], time[jumps + 1]])
    gaps: BoolArray = np.min(np.abs(time[:, None] - edges[None, :]), axis=1) <= distance
    return gaps


def rms(values: FloatArray) -> float:
    return float(np.sqrt(np.mean(values**2)))


# --- T1: basic shape -----------------------------------------------------------------------


@pytest.mark.parametrize(("preset", "seed"), SHAPE_CASES)
def test_output_shape_and_sanity(library: ScenarioLibrary, preset: Preset, seed: int) -> None:
    scenario = library.get(preset, seed)
    time, flux, flux_err = (a.copy() for a in (scenario.time, scenario.flux, scenario.flux_err))
    use = np.ones(time.size, dtype=bool)

    trend, detrended, errors = _detrend(time, flux, flux_err, use, SETTINGS)

    for name, array in (("trend", trend), ("flux", detrended), ("flux_err", errors)):
        assert np.shape(array) == time.shape, name
        assert np.all(np.isfinite(array)), f"{name} has NaN or infinite values"
    # The inputs are left as they were.
    np.testing.assert_array_equal(time, scenario.time)
    np.testing.assert_array_equal(flux, scenario.flux)
    np.testing.assert_array_equal(flux_err, scenario.flux_err)
    assert use.all()

    assert np.all(errors > 0)
    assert np.max(np.abs(errors / scenario.flux_err - 1)) < ERROR_TOLERANCE
    assert abs(np.median(detrended) - 1) < MEDIAN_TOLERANCE


# --- T2: twin test -------------------------------------------------------------------------


@pytest.mark.parametrize(("preset", "seed"), SPOTTED_TWINS, ids=ids(SPOTTED_TWINS))
def test_detrended_spotted_star_matches_its_spot_free_twin(
    runs: DetrendRuns, preset: Preset, seed: int
) -> None:
    # The twins share their noise, so the difference is purely the detrending error.
    spotted, result = runs.get(preset, seed)
    quiet = runs.library.get(preset, seed, spots=False)
    outside = ~transit_window(spotted, 1.5)
    error = rms((result.flux - quiet.flux)[outside]) / sigma(spotted)

    rotation = spotted.answer_key.star.rotation_period_days
    limit = TWIN_RMS_MAX_FAST_ROTATOR if rotation < FAST_ROTATION_DAYS else TWIN_RMS_MAX
    assert error <= limit, f"leftover activity {error:.2f}σ (P_rot {rotation:.2f} d)"


# --- T3: transit preserved -----------------------------------------------------------------

QUIET_PLANETS = (
    [(Preset.EASY, s) for s in EASY_PLANETS]
    + [(Preset.MEDIUM, s) for s in MEDIUM_PLANETS]
    + [(Preset.HARD, s) for s in HARD_PLANETS]
)


@pytest.mark.parametrize(("preset", "seed"), QUIET_PLANETS, ids=ids(QUIET_PLANETS))
def test_unmasked_detrending_keeps_the_transit(
    runs: DetrendRuns, preset: Preset, seed: int
) -> None:
    # Spot-free stars, so only transit absorption is measured (spots are T2's job). Either
    # rule passes: 4 SE is tighter than 10 % at Easy SNRs, 10 % is tighter at Hard SNRs.
    scenario, result = runs.get(preset, seed, spots=False)
    error, true, standard_error = dip_error(scenario, result.flux)
    allowed = max(MAX_Z * standard_error, UNMASKED_DIP_LOSS * true)
    assert abs(error) <= allowed, (
        f"dip off by {error / true:+.1%} ({error / standard_error:+.1f} SE)"
    )


# --- T4: no harm on spot-free stars --------------------------------------------------------


@pytest.mark.parametrize(("preset", "seed"), QUIET_STARS, ids=ids(QUIET_STARS))
def test_spot_free_star_is_left_alone(runs: DetrendRuns, preset: Preset, seed: int) -> None:
    scenario, result = runs.get(preset, seed, spots=False)
    outside = ~transit_window(scenario, 1.5)
    change = rms((result.flux - scenario.flux)[outside]) / sigma(scenario)
    assert change <= NO_HARM_RMS_MAX, f"changed a flat star by {change:.2f}σ"

    ratio = np.std(result.flux[outside]) / np.std(scenario.flux[outside])
    low, high = NO_HARM_STD_RATIO
    assert low <= ratio <= high, f"scatter ratio {ratio:.4f}"


# --- T5: the use argument (mask) -----------------------------------------------------------


def test_unused_points_do_not_shape_the_trend(library: ScenarioLibrary) -> None:
    scenario = library.get(Preset.MEDIUM, MEDIUM_PLANETS[0])
    rng = np.random.default_rng(30)
    for use in (rng.random(scenario.time.size) > 0.1, ~transit_window(scenario, 1.5)):
        base = run_detrend(scenario.time, scenario.flux, scenario.flux_err, use)
        dimmed = np.where(use, scenario.flux, scenario.flux * 0.95)
        changed = run_detrend(scenario.time, dimmed, scenario.flux_err, use)
        np.testing.assert_allclose(changed.trend, base.trend, rtol=0, atol=1e-12)


def test_same_input_gives_the_same_output(library: ScenarioLibrary) -> None:
    scenario = library.get(Preset.HARD, HARD_PLANETS[0])
    first = run_detrend(scenario.time, scenario.flux, scenario.flux_err)
    second = run_detrend(scenario.time, scenario.flux, scenario.flux_err)
    np.testing.assert_array_equal(first.flux, second.flux)
    np.testing.assert_array_equal(first.trend, second.trend)


def test_use_of_the_wrong_length_is_rejected(library: ScenarioLibrary) -> None:
    scenario = library.get(Preset.EASY, EASY_PLANETS[0])
    use = np.ones(scenario.time.size - 1, dtype=bool)
    with pytest.raises(ValueError):
        _detrend(scenario.time, scenario.flux, scenario.flux_err, use, SETTINGS)


MASKED_PLANETS = [(Preset.EASY, s) for s in EASY_PLANETS] + [
    (Preset.MEDIUM, s) for s in MEDIUM_PLANETS
]


@pytest.mark.parametrize(("preset", "seed"), MASKED_PLANETS, ids=ids(MASKED_PLANETS))
def test_masked_transit_is_not_absorbed(runs: DetrendRuns, preset: Preset, seed: int) -> None:
    # The second pass: the transits are known and left out of the trend, so the dip must
    # match the true model within the noise. References: at most 2.9 SE.
    scenario, result = runs.get(preset, seed, mask_transits=True)
    error, _, standard_error = dip_error(scenario, result.flux)
    assert abs(error) < MAX_Z * standard_error, f"dip off by {error / standard_error:+.1f} SE"


@pytest.mark.filterwarnings("error")
def test_unused_stretch_longer_than_the_window(library: ScenarioLibrary) -> None:
    # Points in the middle of the stretch have no usable neighbour within the window.
    scenario = library.get(Preset.MEDIUM, MEDIUM_PLANETS[0], spots=False)
    stretch = (scenario.time >= 5.0) & (scenario.time < 6.0)
    assert np.ptp(scenario.time[stretch]) > SETTINGS.window_days
    result = run_detrend(scenario.time, scenario.flux, scenario.flux_err, ~stretch)
    assert np.all(np.isfinite(result.trend))
    assert np.all(np.isfinite(result.flux))


# --- T6: gap edges and sector ends ---------------------------------------------------------


@pytest.mark.parametrize(("preset", "seed"), SPOTTED_TWINS, ids=ids(SPOTTED_TWINS))
def test_no_blow_ups_at_gap_edges(runs: DetrendRuns, preset: Preset, seed: int) -> None:
    # A smooth error at an edge looks like a dip lasting hours: a 1σ step over ~200 points is
    # a fake signal with SNR ~14, a classic source of false BLS peaks.
    spotted, result = runs.get(preset, seed)
    quiet = runs.library.get(preset, seed, spots=False)
    region = near_edges(spotted.time, SETTINGS.window_days / 2) & ~transit_window(spotted, 1.5)
    worst = np.max(np.abs(result.flux - quiet.flux)[region]) / sigma(spotted)
    assert worst <= EDGE_MAX, f"error of {worst:.2f}σ near an edge"


@pytest.mark.filterwarnings("error")
def test_islands_and_single_points(library: ScenarioLibrary) -> None:
    scenario = library.get(Preset.MEDIUM, MEDIUM_PLANETS[0], spots=False)
    t = scenario.time
    block = (t >= 2.0) & (t < 6.0)
    island = np.flatnonzero(t >= 8.0)[:15]
    single = np.flatnonzero(t >= 10.0)[:1]
    keep = block.copy()
    keep[island] = True
    keep[single] = True
    result = run_detrend(t[keep], scenario.flux[keep], scenario.flux_err[keep])

    assert np.all(np.isfinite(result.trend))
    assert np.all(np.isfinite(result.flux))
    assert np.all(np.isfinite(result.flux_err))
    isolated = t[keep] >= 8.0
    assert np.max(np.abs(result.flux[isolated] - 1)) < 6 * sigma(scenario)


# --- T7: search recovery (slow) ------------------------------------------------------------

BLS_DURATIONS_DAYS = (0.04, 0.08, 0.16, 0.24)
"""Decision 20's box durations, with astropy's default period grid."""
PERIOD_TOLERANCE = 0.01
"""Spec 4.1: a period matches within 1 %."""
HARD_MIN_FOUND = 5
"""Of 12 spotted Hard planets. Spot-free (decision 20): 9. Without detrending: 0. Best
single-pass references: 5-6. Raise this once the pipeline adds a masked second pass."""


def found_after_detrending(runs: DetrendRuns, preset: Preset, seed: int) -> bool:
    scenario, result = runs.get(preset, seed)
    planet = scenario.answer_key.planet
    assert planet is not None
    bls = BoxLeastSquares(scenario.time, result.flux, result.flux_err)
    periodogram = bls.autopower(BLS_DURATIONS_DAYS)
    best = float(periodogram.period[np.argmax(periodogram.power)])
    return abs(best / planet.period_days - 1) < PERIOD_TOLERANCE


@pytest.mark.slow
def test_bls_finds_every_spotted_medium_planet(runs: DetrendRuns) -> None:
    seeds = ScenarioLibrary.seeds(Preset.MEDIUM, 12, scenario_type=PLANET)
    missed = [s for s in seeds if not found_after_detrending(runs, Preset.MEDIUM, s)]
    assert missed == [], f"missed Medium seeds {missed} (spot-free: 12 of 12)"


@pytest.mark.slow
def test_bls_finds_spotted_hard_planets(runs: DetrendRuns) -> None:
    seeds = ScenarioLibrary.seeds(Preset.HARD, 12, scenario_type=PLANET)
    found = [s for s in seeds if found_after_detrending(runs, Preset.HARD, s)]
    assert len(found) >= HARD_MIN_FOUND, f"found only seeds {found}"
