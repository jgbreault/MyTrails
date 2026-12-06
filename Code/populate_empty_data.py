"""Fills in Data/my_trails.csv and rebuilds Data/my_trails_simplified.csv,
Data/my_days.csv, and Data/my_days_simplified.csv from it."""

import math
from bisect import bisect_left
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import requests
import xml.etree.ElementTree as ET

MY_TRAILS_CSV = Path("../Data/My_Trails/my_trails.csv")
MY_TRAILS_SIMPLIFIED_CSV = Path("../Data/My_Trails/my_trails_simplified.csv")
MY_DAYS_CSV = Path("../Data/My_Days/my_days.csv")
MY_DAYS_SIMPLIFIED_CSV = Path("../Data/My_Days/my_days_simplified.csv")

GPS_DIR = Path("../Data/GPS")
WEATHER_DIR = Path("../Data/Weather")

GPX_NAMESPACE = {"g": "http://www.topografix.com/GPX/1/1"}
CAMPSITE_CLUSTER_RADIUS_METERS = 50
LOOP_CLOSURE_RADIUS_METERS = 100

HIKING_PACE_KMH = 3
FIRST_LAST_DAY_OFFSET_HOURS = 0
BASE_MIDPOINT_HOUR = 12

REQUIRED_FIELDS = ["trail_name", "country", "latitude", "longitude", "start_date", "end_date"]
WEATHER_FIELDS = ["max_temp", "min_temp", "precipitation"]
GEOSPATIAL_FIELDS = [
    "distance", "elevation_gain", "elevation_loss",
    "dist_per_day", "gain_per_day", "loss_per_day",
    "max_elevation", "min_elevation", "max_slope", "avg_slope",
]

MY_TRAILS_COLUMNS = [
    "trail_name", "park", "province", "country", "latitude", "longitude",
    "start_date", "end_date", "num_days", "distance", "elevation_gain", "elevation_loss",
    "dist_per_day", "gain_per_day", "loss_per_day", "max_elevation", "min_elevation",
    "max_slope", "avg_slope", "max_temp", "min_temp", "precipitation", "route", "route_extension",
]
MY_TRAILS_SIMPLIFIED_COLUMNS = [
    "trail_name", "park", "province", "country", "num_days",
    "distance", "elevation_gain", "max_temp", "min_temp", "precipitation",
]
MY_DAYS_COLUMNS = [
    "trail_name", "park", "province", "country", "latitude", "longitude", "date",
    "distance", "elevation_gain", "elevation_loss", "max_elevation", "min_elevation",
    "max_slope", "avg_slope", "max_temp", "min_temp", "precipitation",
]
MY_DAYS_SIMPLIFIED_COLUMNS = [
    "trail_name", "park", "province", "country", "date",
    "distance", "elevation_gain", "max_temp", "min_temp", "precipitation",
]


def fileSafeName(trailName):
    return trailName.replace(" ", "_")


def validateRequiredFields(trail):
    missing = [field for field in REQUIRED_FIELDS if pd.isna(trail[field])]
    if missing:
        raise ValueError(f"{trail.trail_name!r}: missing required field(s): {', '.join(missing)}")


def resolveNumDays(trail):
    computedDays = (trail.end_date - trail.start_date).days + 1
    if pd.notna(trail.num_days):
        if int(trail.num_days) != computedDays:
            raise ValueError(
                f"{trail.trail_name!r}: num_days is {int(trail.num_days)}, "
                f"but start_date/end_date span {computedDays} day(s)"
            )
        return int(trail.num_days)
    return computedDays


def haversine(lat1, lon1, lat2, lon2):
    earthRadius = 6371000
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    deltaPhi = math.radians(lat2 - lat1)
    deltaLambda = math.radians(lon2 - lon1)
    a = math.sin(deltaPhi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(deltaLambda / 2) ** 2
    return 2 * earthRadius * math.asin(math.sqrt(a))


# ---------------------------------------------------------------------------
# GPX / geospatial
# ---------------------------------------------------------------------------

def nearestPointIndex(points, lat, lon, searchStart):
    """Nearest trackpoint at or after searchStart."""
    candidates = points[searchStart:]
    distances = [haversine(lat, lon, pointLat, pointLon) for pointLat, pointLon, _ in candidates]
    return searchStart + distances.index(min(distances))


def findCampsiteBoundaries(points, campsites):
    """Index into points of each campsite, in visit order. Campsites are assumed to be
    listed in visit order, so each one only searches the track after the previous one's
    match; after a match, the whole local dwell cluster around it is skipped too -
    otherwise a loop trail passing within a few meters of the same spot twice would snap
    two different overnight stays onto the same cluster."""
    boundaries = []
    searchStart = 0
    for lat, lon in campsites:
        idx = nearestPointIndex(points, lat, lon, searchStart)
        boundaries.append(idx)
        matchLat, matchLon, _ = points[idx]
        searchStart = idx + 1
        while (
            searchStart < len(points)
            and haversine(matchLat, matchLon, points[searchStart][0], points[searchStart][1])
            < CAMPSITE_CLUSTER_RADIUS_METERS
        ):
            searchStart += 1
    return boundaries


def closeLoop(points):
    """If a loop trail's last trackpoint is within LOOP_CLOSURE_RADIUS_METERS of its
    first, GPS/DEM noise can leave them with slightly different recorded elevations
    even though they're the same spot - which would otherwise show up as a non-zero
    net elevation change over the trail. Snapping the last point onto the first
    guarantees total elevation gain equals total elevation loss, as a true loop's
    should. Also reports whether it did this, so the caller can exclude the resulting
    synthetic final segment (real distance, fabricated elevation change) from slope
    stats - it's not a real measured slope."""
    first, last = points[0], points[-1]
    if haversine(first[0], first[1], last[0], last[1]) < LOOP_CLOSURE_RADIUS_METERS:
        return points[:-1] + [first], True
    return points, False


def parseGpx(gpxPath):
    root = ET.parse(gpxPath).getroot()

    points = [
        (float(trkpt.get("lat")), float(trkpt.get("lon")), float(trkpt.find("g:ele", GPX_NAMESPACE).text))
        for trkpt in root.findall(".//g:trkpt", GPX_NAMESPACE)
    ]
    points, loopClosed = closeLoop(points)

    campsites = []
    for wpt in root.findall(".//g:wpt", GPX_NAMESPACE):
        name = wpt.find("g:name", GPX_NAMESPACE)
        if name is not None and name.text == "Campsite":
            campsites.append((float(wpt.get("lat")), float(wpt.get("lon"))))

    return points, campsites, loopClosed


def parseTrailTrack(trail, numDays):
    """Parses the trail's GPX file and computes its geospatial stats, split into one
    segment per day on its campsite waypoints. Returns None if the trail has no GPX file."""
    gpxPath = GPS_DIR / f"{fileSafeName(trail.trail_name)}.gpx"
    if not gpxPath.exists():
        return None

    points, campsites, loopClosed = parseGpx(gpxPath)
    boundaries = findCampsiteBoundaries(points, campsites)
    if len(boundaries) != numDays - 1:
        raise ValueError(
            f"{trail.trail_name!r}: {len(boundaries)} campsite(s) in {gpxPath}, "
            f"expected {numDays - 1} for a {numDays}-day trail"
        )
    segmentBounds = [0] + boundaries + [len(points) - 1]

    cumulativeDist = [0.0]
    for (lat1, lon1, _), (lat2, lon2, _) in zip(points[:-1], points[1:]):
        cumulativeDist.append(cumulativeDist[-1] + haversine(lat1, lon1, lat2, lon2))

    elevations = np.array([point[2] for point in points])
    slopeAngles = np.degrees(np.arctan2(np.abs(np.diff(elevations)), np.diff(cumulativeDist)))
    # The final segment's elevation change is fabricated by closeLoop, not measured -
    # excluded from slope stats so it can't surface as a (possibly steep) max/avg slope.
    slopeValid = np.ones(len(slopeAngles), dtype=bool)
    if loopClosed:
        slopeValid[-1] = False

    dayRows = []
    for dayNumber, (startIdx, endIdx) in enumerate(zip(segmentBounds[:-1], segmentBounds[1:]), start=1):
        dayDistance = elevationGain = elevationLoss = 0.0
        for i in range(startIdx, endIdx):
            lat1, lon1, ele1 = points[i]
            lat2, lon2, ele2 = points[i + 1]
            dayDistance += haversine(lat1, lon1, lat2, lon2)
            elevDiff = ele2 - ele1
            if elevDiff > 0:
                elevationGain += elevDiff
            else:
                elevationLoss += -elevDiff

        dayElevations = elevations[startIdx:endIdx + 1]
        daySlopeAngles = slopeAngles[startIdx:endIdx]
        daySlopeValid = slopeValid[startIdx:endIdx]
        # Falls back to the full (unmasked) set on the off chance a day is nothing but
        # that excluded final segment, rather than erroring on an empty max/mean.
        validDaySlopeAngles = daySlopeAngles[daySlopeValid] if daySlopeValid.any() else daySlopeAngles
        endLat, endLon, endElevation = points[endIdx]

        dayRows.append({
            "day": dayNumber,
            "latitude": endLat,
            "longitude": endLon,
            "elevation": endElevation,
            "distance": dayDistance / 1000,
            "elevation_gain": elevationGain,
            "elevation_loss": elevationLoss,
            "max_elevation": dayElevations.max(),
            "min_elevation": dayElevations.min(),
            "max_slope": validDaySlopeAngles.max(),
            "avg_slope": validDaySlopeAngles.mean(),
        })

    validSlopeAngles = slopeAngles[slopeValid] if slopeValid.any() else slopeAngles

    distance = cumulativeDist[-1] / 1000
    trailGeospatial = {
        "distance": distance,
        "elevation_gain": sum(row["elevation_gain"] for row in dayRows),
        "elevation_loss": sum(row["elevation_loss"] for row in dayRows),
        "dist_per_day": distance / numDays,
        "gain_per_day": sum(row["elevation_gain"] for row in dayRows) / numDays,
        "loss_per_day": sum(row["elevation_loss"] for row in dayRows) / numDays,
        "max_elevation": elevations.max(),
        "min_elevation": elevations.min(),
        "max_slope": validSlopeAngles.max(),
        "avg_slope": validSlopeAngles.mean(),
    }

    return {
        "points": points,
        "segmentBounds": segmentBounds,
        "cumulativeDist": cumulativeDist,
        "campsiteLatLons": [(points[i][0], points[i][1]) for i in boundaries],
        "campsiteElevations": [points[i][2] for i in boundaries],
        "trailGeospatial": trailGeospatial,
        "dayRows": dayRows,
    }


# ---------------------------------------------------------------------------
# Weather
# ---------------------------------------------------------------------------

def fetchHourlyArchive(latitude, longitude, elevation, date, cache):
    """One day's full hourly temperature/precipitation series at a location, cached by
    (rounded location, elevation, date) so re-running the script - or sampling the same
    day from several nearby trackpoints - doesn't re-hit the API each time."""
    key = (round(latitude, 3), round(longitude, 3), None if elevation is None else round(elevation), date.isoformat())
    if key not in cache:
        params = {
            "latitude": latitude,
            "longitude": longitude,
            "start_date": date.isoformat(),
            "end_date": date.isoformat(),
            "hourly": "temperature_2m,precipitation",
            "timezone": "auto",
        }
        if elevation is not None:
            params["elevation"] = elevation
        response = requests.get("https://archive-api.open-meteo.com/v1/archive", params=params, timeout=20)
        if not response.ok:
            raise RuntimeError(
                f"Weather fetch failed for ({latitude}, {longitude}) {date}: "
                f"HTTP {response.status_code} - {response.text}"
            )
        cache[key] = response.json()["hourly"]
    return cache[key]


def weatherAtHour(latitude, longitude, elevation, baseDate, hour, cache):
    """(timestamp, temp, precipitation) for one hour offset from baseDate's midnight -
    hour isn't limited to [0, 23], so an offset like -2 or 27 correctly rolls over into
    the adjacent calendar date (and looks up that date's weather) rather than silently
    clamping back onto baseDate."""
    timestamp = datetime.combine(baseDate, datetime.min.time()) + timedelta(hours=hour)
    hourly = fetchHourlyArchive(latitude, longitude, elevation, timestamp.date(), cache)
    return timestamp, hourly["temperature_2m"][timestamp.hour], hourly["precipitation"][timestamp.hour]


def hikingWindowHours(dayDistanceKm, totalDays, isFirstDay, isLastDay):
    """The hiking window is centered on BASE_MIDPOINT_HOUR, shifted later on day 1 and
    earlier on the last day of multi-day trips (leaving later and returning earlier on
    travel days); single-day trips stay centered. Window duration comes from the day's
    distance and an assumed hiking pace."""
    midpoint = BASE_MIDPOINT_HOUR
    if totalDays > 1:
        if isFirstDay:
            midpoint += FIRST_LAST_DAY_OFFSET_HOURS
        elif isLastDay:
            midpoint -= FIRST_LAST_DAY_OFFSET_HOURS
    duration = dayDistanceKm / HIKING_PACE_KMH
    return midpoint - duration / 2, midpoint + duration / 2


def dayWeatherStats(points, cumulativeDist, startIdx, endIdx, windowStart, windowEnd, date, cache):
    """One (timestamp, temp, precipitation) row per hour actually hiked within
    [windowStart, windowEnd], each with its own location interpolated along the track by
    assuming constant pace from the window's start."""
    dayStartDist = cumulativeDist[startIdx]
    localCumDist = [cumulativeDist[i] - dayStartDist for i in range(startIdx, endIdx + 1)]

    hourlySamples = []
    for hour in range(round(windowStart), round(windowEnd) + 1):
        elapsedHours = max(0.0, hour - windowStart)
        targetDist = min(elapsedHours * HIKING_PACE_KMH * 1000, localCumDist[-1])
        pointIdx = startIdx + min(bisect_left(localCumDist, targetDist), len(localCumDist) - 1)
        lat, lon, elevation = points[pointIdx]
        hourlySamples.append(weatherAtHour(lat, lon, elevation, date, hour, cache))
    return hourlySamples


def campHourlyWeather(lat, lon, elevation, date, fromHour, toHour, cache):
    """One (timestamp, temp, precipitation) row per hour spent stationary at camp, from
    fromHour up to but excluding toHour, both relative to date's midnight - typically the
    overnight stretch between one day's hiking window ending and the next day's
    beginning, which otherwise has no weather data at all."""
    return [weatherAtHour(lat, lon, elevation, date, hour, cache) for hour in range(fromHour, toHour)]


def fetchTrackHourlyWeather(trail, numDays, track, cache):
    """Hourly weather for a trail WITH a GPX track: each day's hiking hours are sampled
    at the track position reached by that hour (assuming constant pace), and the
    overnight hours between days are sampled at that night's campsite."""
    points = track["points"]
    segmentBounds = track["segmentBounds"]
    cumulativeDist = track["cumulativeDist"]
    campsiteLatLons = track["campsiteLatLons"]
    campsiteElevations = track["campsiteElevations"]

    hourRows = []
    dayWindows = []
    for dayNumber, (startIdx, endIdx) in enumerate(zip(segmentBounds[:-1], segmentBounds[1:]), start=1):
        date = trail.start_date + timedelta(days=dayNumber - 1)
        isFirstDay = dayNumber == 1
        isLastDay = dayNumber == numDays
        dayDistanceKm = (cumulativeDist[endIdx] - cumulativeDist[startIdx]) / 1000
        windowStart, windowEnd = hikingWindowHours(dayDistanceKm, numDays, isFirstDay, isLastDay)
        dayWindows.append((date, windowStart, windowEnd))

        for timestamp, temp, precip in dayWeatherStats(
            points, cumulativeDist, startIdx, endIdx, windowStart, windowEnd, date, cache
        ):
            hourRows.append({"datetime": timestamp, "temperature": temp, "precipitation": precip})

    # Overnight hours at camp, between the end of one day's hiking window and the start
    # of the next - stationary at that night's campsite (not interpolated along the
    # track), since otherwise the whole overnight stretch would have no weather data.
    for nightNumber in range(numDays - 1):
        date, _, windowEnd = dayWindows[nightNumber]
        _, nextWindowStart, _ = dayWindows[nightNumber + 1]
        lat, lon = campsiteLatLons[nightNumber]
        elevation = campsiteElevations[nightNumber]
        # nextWindowStart is relative to the next day's own midnight, so +24 puts it in
        # the same hour-offset units as windowEnd (relative to this night's date).
        for timestamp, temp, precip in campHourlyWeather(
            lat, lon, elevation, date, round(windowEnd) + 1, round(nextWindowStart) + 24, cache
        ):
            hourRows.append({"datetime": timestamp, "temperature": temp, "precipitation": precip})

    hourly = pd.DataFrame(hourRows).sort_values("datetime").reset_index(drop=True)
    # Each hour's day is whichever calendar date it actually falls on - so of an
    # overnight stretch spanning midnight, the hours before midnight count toward the
    # day you arrived at camp, and the hours after count toward the day you leave it.
    hourly["day"] = [(timestamp.date() - trail.start_date).days + 1 for timestamp in hourly.datetime]
    return hourly[["day", "datetime", "temperature", "precipitation"]].round({"temperature": 1, "precipitation": 1})


def fetchStationaryHourlyWeather(trail, numDays, cache):
    """Hourly weather for a trail with NO GPX track: every hour of every day, sampled at
    the trailhead's own coordinates (there's no track to interpolate a position from, and
    no measured elevation to correct for, so Open-Meteo's own grid elevation is used)."""
    hourRows = []
    for dayOffset in range(numDays):
        date = trail.start_date + timedelta(days=dayOffset)
        for hour in range(24):
            timestamp, temp, precip = weatherAtHour(trail.latitude, trail.longitude, None, date, hour, cache)
            hourRows.append({"datetime": timestamp, "temperature": temp, "precipitation": precip})

    hourly = pd.DataFrame(hourRows).sort_values("datetime").reset_index(drop=True)
    hourly["day"] = [(timestamp.date() - trail.start_date).days + 1 for timestamp in hourly.datetime]
    return hourly[["day", "datetime", "temperature", "precipitation"]].round({"temperature": 1, "precipitation": 1})


def ensureHourlyWeather(trail, numDays, track, cache):
    """Hourly temp/precipitation for the whole trip, one row per hour. Cached per trail
    so re-running the script doesn't re-hit the API."""
    weatherPath = WEATHER_DIR / f"{fileSafeName(trail.trail_name)}_weather.csv"
    if weatherPath.exists():
        return pd.read_csv(weatherPath, parse_dates=["datetime"])

    if track is not None:
        hourly = fetchTrackHourlyWeather(trail, numDays, track, cache)
    else:
        hourly = fetchStationaryHourlyWeather(trail, numDays, cache)

    # Each hour's precipitation is the rain that fell during the hour ENDING at that
    # timestamp (not starting at it), so the very first hour's value is rain from
    # before the trip even started - not meaningful, so it's nulled out.
    hourly.loc[hourly.index[0], "precipitation"] = np.nan

    WEATHER_DIR.mkdir(parents=True, exist_ok=True)
    hourly.to_csv(weatherPath, index=False)
    return hourly


def aggregateDaily(hourly, startDate, numDays):
    """One row per day (1..numDays) of max/min temp and total precipitation, from the
    hourly data. reindex guarantees exactly numDays rows even if a day had no samples."""
    daily = (
        hourly.groupby("day")
        .agg(max_temp=("temperature", "max"), min_temp=("temperature", "min"), precipitation=("precipitation", "sum"))
        .reindex(range(1, numDays + 1))
    )
    daily["date"] = [startDate + timedelta(days=day - 1) for day in daily.index]
    return daily.reset_index(drop=True).round({"max_temp": 1, "min_temp": 1, "precipitation": 1})


# ---------------------------------------------------------------------------
# Per-trail assembly
# ---------------------------------------------------------------------------

def fillMissing(trail, fields, values):
    for field in fields:
        if pd.isna(trail[field]):
            trail[field] = values[field]
    return trail


def processTrail(trail, cache):
    validateRequiredFields(trail)
    numDays = resolveNumDays(trail)
    trail["num_days"] = numDays

    track = parseTrailTrack(trail, numDays)

    hourlyWeather = ensureHourlyWeather(trail, numDays, track, cache)
    dailyWeather = aggregateDaily(hourlyWeather, trail.start_date, numDays)
    weatherTotals = {
        "max_temp": dailyWeather.max_temp.max(),
        "min_temp": dailyWeather.min_temp.min(),
        "precipitation": dailyWeather.precipitation.sum(),
    }
    trail = fillMissing(trail, WEATHER_FIELDS, weatherTotals)

    if track is None:
        return trail, None

    trail = fillMissing(trail, GEOSPATIAL_FIELDS, track["trailGeospatial"])

    # dayRows and dailyWeather are both ordered day 1..numDays, so they line up positionally.
    days = pd.DataFrame(track["dayRows"]).reset_index(drop=True)
    days["date"] = dailyWeather.date
    days["max_temp"] = dailyWeather.max_temp
    days["min_temp"] = dailyWeather.min_temp
    days["precipitation"] = dailyWeather.precipitation
    days["trail_name"] = trail.trail_name
    days["park"] = trail.park
    days["province"] = trail.province
    days["country"] = trail.country

    return trail, days[MY_DAYS_COLUMNS]


def main():
    trails = pd.read_csv(MY_TRAILS_CSV, parse_dates=["start_date", "end_date"])
    trails["start_date"] = trails.start_date.dt.date
    trails["end_date"] = trails.end_date.dt.date

    cache = {}
    processedTrails = []
    allDays = []
    for _, trail in trails.iterrows():
        trail, days = processTrail(trail.copy(), cache)
        processedTrails.append(trail)
        if days is not None:
            allDays.append(days)
        else:
            print(f"Skipping geospatial data and days for {trail.trail_name!r}: no GPX file found")

    roundToInt = ["elevation_gain", "elevation_loss", "gain_per_day", "loss_per_day", "max_elevation", "min_elevation"]

    trails = pd.DataFrame(processedTrails)[MY_TRAILS_COLUMNS].round({
        "distance": 1, "dist_per_day": 1, "max_slope": 1, "avg_slope": 1,
        "max_temp": 1, "min_temp": 1, "precipitation": 1,
        **{column: 0 for column in roundToInt},
    }).astype({"num_days": "Int64", **{column: "Int64" for column in roundToInt}})
    days = pd.concat(allDays, ignore_index=True).round({
        "distance": 1, "max_slope": 1, "avg_slope": 1, "max_temp": 1, "min_temp": 1, "precipitation": 1,
        "elevation_gain": 0, "elevation_loss": 0, "max_elevation": 0, "min_elevation": 0,
    }).astype({"elevation_gain": "Int64", "elevation_loss": "Int64", "max_elevation": "Int64", "min_elevation": "Int64"})

    trails.to_csv(MY_TRAILS_CSV, index=False)
    trails[MY_TRAILS_SIMPLIFIED_COLUMNS].to_csv(MY_TRAILS_SIMPLIFIED_CSV, index=False)
    days.to_csv(MY_DAYS_CSV, index=False)
    days[MY_DAYS_SIMPLIFIED_COLUMNS].to_csv(MY_DAYS_SIMPLIFIED_CSV, index=False)


if __name__ == "__main__":
    main()
