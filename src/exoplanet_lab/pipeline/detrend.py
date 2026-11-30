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


def robust_quadratic_center(x, y, k_low, k_high, n_iter):

    keep = np.ones(x.size, dtype=bool)
    coeffs = np.polyfit(x, y, 2)

    for _ in range(n_iter):
        model = np.polyval(coeffs, x)
        resid = y - model
        r = resid[keep]
        sigma = 1.4826 * np.median(np.abs(r - np.median(r)))
        new_keep = (resid > -k_low * sigma) & (resid < k_high * sigma)

        if new_keep.sum() < 3 or np.array_equal(new_keep, keep) or sigma == 0:
            break

        keep = new_keep
        coeffs = np.polyfit(x[keep], y[keep], 2)

    return coeffs[-1]


def detrend(time, flux, flux_err, use, settings):

    trend = np.zeros(flux.size)
    half = settings.window_days / 2
    k_low = settings.clip_low_sigma
    k_high = settings.clip_high_sigma
    n_iter = settings.clip_iterations

    for i in range(time.size):
        near = (np.abs(time - time[i]) <= half) & use

        if near.sum() >= 3:
            x = time[near] - time[i]
            y = flux[near]
            trend[i] = robust_quadratic_center(x, y, k_low, k_high, n_iter)
        else:
            trend[i] = np.nan

    good = np.isfinite(trend)
    bad = ~good

    if good.any():
        trend[bad] = np.interp(time[bad], time[good], trend[good])

    detrended_flux = flux / trend
    errors = flux_err / trend

    return trend, detrended_flux, errors