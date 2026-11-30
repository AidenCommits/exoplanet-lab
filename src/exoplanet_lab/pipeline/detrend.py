"""Step 1, detrend: remove slow stellar variability (spec 3.1).

Written by the owner. This file fixes only the interface the app and the tests rely on.
"""

from dataclasses import dataclass

from exoplanet_lab.lightcurve import BoolArray, FloatArray, LightCurve
from exoplanet_lab.pipeline.settings import DetrendSettings
import numpy as np


@dataclass(frozen=True)
class DetrendResult:
    """The light curve with slow variability removed, plus what the app needs to chart it.

    All arrays have one entry per observed point, in the input's order.
    """

    time: FloatArray
    """Time stamps in days, the same as the input's."""
    raw_flux: FloatArray
    """The input flux, unchanged."""
    trend: FloatArray
    """The estimated slow variability, in the input's flux units (around 1)."""
    flux: FloatArray
    """Detrended relative flux: around 1 out of transit, with short signals such as transits
    kept."""
    flux_err: FloatArray
    """1σ uncertainty of each detrended flux point."""
    excluded: BoolArray
    """True for points left out when estimating the trend (for example, masked or clipped)."""


def detrend(time, flux, flux_err, use, settings):

    trend = np.zeros(flux.size)
    half = settings.window_days / 2

    for i in range(time.size):
        near = (np.abs(time - time[i]) <= half) & use

        if near.sum() >= 3:
            x = time[near] - time[i]
            trend[i] = np.polyfit(x, flux[near], 2)[-1]
        else:
            trend[i] = np.nan

    good = np.isfinite(trend)
    bad = ~good

    if good.any():
        trend[bad] = np.interp(time[bad], time[good], trend[good])

    detrended_flux = flux / trend
    errors = flux_err / trend

    return trend, detrended_flux, errors