"""Pre-ignition fire-weather risk from the sensor's own temperature and RH.

Uses the Chandler Burning Index (Chandler et al., 1983), which needs only air
temperature and relative humidity — exactly what every node measures under
the canopy. Gives the "predict fires before they start" capability without
external weather data.
"""


def chandler_burning_index(temp_c: float, rh: float) -> float:
    rh = max(0.0, min(100.0, rh))
    return (((110 - 1.373 * rh) - 0.54 * (10.20 - temp_c)) * (124 * 10 ** (-0.0142 * rh))) / 60


LEVELS = [(97.5, "extreme"), (90, "very_high"), (75, "high"), (50, "moderate"), (-1e9, "low")]


def risk_level(cbi: float) -> str:
    for th, name in LEVELS:
        if cbi >= th:
            return name
    return "low"


def weighted_centroid(points):
    """points: [(lat, lon, weight)] -> (lat, lon) or None."""
    w = sum(p[2] for p in points)
    if w <= 0:
        return None
    return (sum(p[0] * p[2] for p in points) / w, sum(p[1] * p[2] for p in points) / w)
