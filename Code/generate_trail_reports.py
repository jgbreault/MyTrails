"""Generates a 2-page PDF report for every trail with a GPX track directly in
Data/GPS/ (Data/GPS/temp/ is not a trail - it's skipped).

Page 1: trail name, location, a day-by-day distance/elevation/slope table, and the
route map.
Page 2: a day-by-day temperature/precipitation table, the weather plot, and the
elevation/distance plot.

Both the route map / elevation-distance / weather plots and the trail's row(s) in
the CSVs are assumed to already exist - this script errors instead of generating
them, since silently regenerating stale-looking output here would hide whether the
upstream notebooks actually ran.
"""

from pathlib import Path

import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
import matplotlib.image as mpimg
import matplotlib.backends.backend_pdf

MY_TRAILS_CSV = Path("../Data/My_Trails/my_trails.csv")
MY_DAYS_CSV = Path("../Data/My_Days/my_days.csv")
GPS_DIR = Path("../Data/GPS")

ROUTE_MAP_DIR = Path("../Plots/My_Trails/Single_Trail_Plots/Route_Maps")
ELEVATION_DISTANCE_DIR = Path("../Plots/My_Trails/Single_Trail_Plots/Elevation_Distance")
WEATHER_DIR = Path("../Plots/My_Trails/Single_Trail_Plots/Weather")
REPORTS_DIR = Path("../Plots/My_Trails/Single_Trail_Plots/Reports")

PAGE_WIDTH, PAGE_HEIGHT = 8.5, 11
# Matplotlib rasterizes imshow'd images (the route map/elevation/weather PNGs) at the
# figure's own dpi rather than their source resolution - the default of 100 is soft
# for print, so this is set well above it.
PAGE_DPI = 300
CONTENT_LEFT, CONTENT_RIGHT = 0.07, 0.93
PAGE_BOTTOM = 0.04
# Where the trail name's top sits on page 1.
TITLE_TOP = 0.97
# Kept well above the plot images' own titles (~17pt once those plots are scaled down
# to the page's content width) so the trail name still reads as the top of the
# hierarchy, while leaving most of page 1's height for the table and route map.
TITLE_FONTSIZE = 22
LOCATION_FONTSIZE = 13
# Where both pages' tables start - page 1's below its title/location block, page 2's
# at the same height so the two pages line up despite page 1 having that extra block.
TABLE_TOP = 0.91
# Vertical gap between stacked elements (table -> image, image -> image).
ELEMENT_GAP = 0.02

DISTANCE_TABLE_COLUMNS = [
    ("date", "Date", "{}"), ("distance", "Distance (km)", "{:.1f}"),
    ("elevation_gain", "Elevation Gain (m)", "{:.0f}"), ("elevation_loss", "Elevation Loss (m)", "{:.0f}"),
    ("max_slope", "Max Slope (°)", "{:.1f}"), ("avg_slope", "Avg Slope (°)", "{:.1f}"),
]
DISTANCE_TABLE_TOTALS = {"distance": "sum", "elevation_gain": "sum", "elevation_loss": "sum"}

WEATHER_TABLE_COLUMNS = [
    ("date", "Date", "{}"), ("max_temp", "Max Temperature (°C)", "{:.1f}"),
    ("min_temp", "Min Temperature (°C)", "{:.1f}"), ("precipitation", "Precipitation (mm)", "{:.1f}"),
]
WEATHER_TABLE_TOTALS = {"precipitation": "sum"}  # max/min temperature get a "-" total, not a sum


def fileSafeName(trailName):
    return trailName.replace(" ", "_")


def requirePath(path, description):
    if not path.exists():
        raise FileNotFoundError(f"{description} not found: {path}")
    return path


def formatLocation(trail):
    """"Park, Province, Country", skipping whichever of those three are null -
    rather than a fixed fallback chain, since all three (not just the most specific
    one present) are wanted on the page when available."""
    parts = [trail.get(field) for field in ("park", "province", "country")]
    return ", ".join(str(part) for part in parts if pd.notna(part))


def imageHeightFrac(image, widthFrac):
    pixelHeight, pixelWidth = image.shape[0], image.shape[1]
    return widthFrac * PAGE_WIDTH / PAGE_HEIGHT * pixelHeight / pixelWidth


def loadImage(path):
    """Loads `path` and crops the near-white margin matplotlib leaves around a plot
    (saved without bbox_inches="tight"), so the image's bounding box hugs its actual
    content instead of padding out the gap around it on the report page."""
    image = mpimg.imread(path)
    content = (image[..., :3] < 0.99).any(axis=2)
    rows, cols = np.where(content.any(axis=1))[0], np.where(content.any(axis=0))[0]
    if rows.size == 0 or cols.size == 0:
        return image
    top, bottom, left, right = rows[0], rows[-1], cols[0], cols[-1]
    pad = int(max(bottom - top, right - left) * 0.01)
    top, left = max(top - pad, 0), max(left - pad, 0)
    bottom, right = min(bottom + pad, image.shape[0] - 1), min(right + pad, image.shape[1] - 1)
    return image[top:bottom + 1, left:right + 1]


def addImage(fig, image, top, maxHeightFrac=None, left=CONTENT_LEFT, right=CONTENT_RIGHT):
    """Places `image` spanning [left, right] with its native aspect ratio, anchored
    at `top`. If `maxHeightFrac` is given and the image would otherwise be taller than
    that (e.g. a long trail's table leaves little room below it), it's shrunk - and
    re-centered horizontally - to fit instead of overflowing the page. Returns the
    image's bottom y, so the next element can stack under it."""
    widthFrac = right - left
    heightFrac = imageHeightFrac(image, widthFrac)
    if maxHeightFrac is not None and heightFrac > maxHeightFrac:
        widthFrac *= maxHeightFrac / heightFrac
        heightFrac = maxHeightFrac
        left = (left + right) / 2 - widthFrac / 2
    axis = fig.add_axes([left, top - heightFrac, widthFrac, heightFrac])
    axis.imshow(image)
    axis.axis("off")
    return top - heightFrac


def addTable(fig, dayRows, columns, top, totals=None):
    """A day-by-day table for `columns` (field, label, format) triples, anchored at
    `top`. If `totals` is given (a {field: "sum"} map), an extra bold row is appended
    - "Total" under the date column, the summed value under each field in `totals`,
    and a dash under every other (non-date) column, since e.g. summing a temperature
    isn't meaningful."""
    rowHeight = 0.024
    headerHeight = 0.032
    totals = totals or {}
    numRows = len(dayRows) + (1 if totals else 0)
    tableHeight = headerHeight + rowHeight * numRows
    bottom = top - tableHeight

    axis = fig.add_axes([CONTENT_LEFT, bottom, CONTENT_RIGHT - CONTENT_LEFT, tableHeight])
    axis.axis("off")

    columnLabels = [label for _, label, _ in columns]
    cellText = [
        [fmt.format(day[field]) for field, _, fmt in columns]
        for _, day in dayRows.iterrows()
    ]
    if totals:
        cellText.append([
            "Total" if field == "date" else fmt.format(dayRows[field].sum()) if field in totals else "-"
            for field, _, fmt in columns
        ])

    table = axis.table(cellText=cellText, colLabels=columnLabels, cellLoc="center", loc="center")
    table.auto_set_font_size(False)
    table.set_fontsize(9)
    table.scale(1, 1.6)
    # Columns are otherwise all equal width, which is too narrow for "Max Slope (°)"
    # et al. next to single-digit numbers - widen each to fit its own header/content.
    table.auto_set_column_width(col=list(range(len(columnLabels))))

    if totals:
        for col in range(len(columnLabels)):
            table[(len(dayRows) + 1, col)].set_text_props(fontweight="bold")

    return bottom


def buildTitlePage(trailName, trail, trailNumber, dayRows):
    fig = plt.figure(figsize=(PAGE_WIDTH, PAGE_HEIGHT), dpi=PAGE_DPI)

    fig.text(0.5, TITLE_TOP, trailName, ha="center", va="top", fontsize=TITLE_FONTSIZE, fontweight="bold")
    fig.text(CONTENT_LEFT, TITLE_TOP, str(trailNumber), ha="left", va="top", fontsize=TITLE_FONTSIZE, fontweight="bold")

    location = formatLocation(trail)
    if location:
        fig.text(0.5, TABLE_TOP + 0.03, location, ha="center", va="top", fontsize=LOCATION_FONTSIZE, fontweight="normal")

    headerBottom = addTable(fig, dayRows, DISTANCE_TABLE_COLUMNS, TABLE_TOP, totals=DISTANCE_TABLE_TOTALS)
    headerBottom -= ELEMENT_GAP

    # However long the table ends up (a multi-day trail pushes this up), the route map
    # is shrunk to fit whatever room remains above the page's bottom margin rather than
    # overflowing past it.
    routeMapPath = requirePath(ROUTE_MAP_DIR / f"{fileSafeName(trailName)}.png", "Route map")
    routeMapImage = loadImage(routeMapPath)
    addImage(fig, routeMapImage, headerBottom, maxHeightFrac=headerBottom - PAGE_BOTTOM)

    return fig


def buildDetailPage(trailName, dayRows):
    fig = plt.figure(figsize=(PAGE_WIDTH, PAGE_HEIGHT), dpi=PAGE_DPI)

    tableBottom = addTable(fig, dayRows, WEATHER_TABLE_COLUMNS, TABLE_TOP, totals=WEATHER_TABLE_TOTALS)

    weatherPath = requirePath(WEATHER_DIR / f"{fileSafeName(trailName)}.png", "Weather plot")
    elevationDistancePath = requirePath(
        ELEVATION_DISTANCE_DIR / f"{fileSafeName(trailName)}.png", "Elevation/distance plot"
    )
    weatherImage = loadImage(weatherPath)
    elevationImage = loadImage(elevationDistancePath)

    # However long the table ends up (a multi-day trail pushes this up), both plots
    # are shrunk by the same factor to fit whatever room remains above the page's
    # bottom margin rather than overflowing past it.
    widthFrac = CONTENT_RIGHT - CONTENT_LEFT
    nativeHeights = [imageHeightFrac(image, widthFrac) for image in (weatherImage, elevationImage)]
    available = (tableBottom - ELEMENT_GAP) - ELEMENT_GAP - PAGE_BOTTOM
    scale = min(1, available / sum(nativeHeights))

    y = tableBottom - ELEMENT_GAP
    y = addImage(fig, weatherImage, y, maxHeightFrac=nativeHeights[0] * scale)
    y -= ELEMENT_GAP
    addImage(fig, elevationImage, y, maxHeightFrac=nativeHeights[1] * scale)

    return fig


def buildTrailReport(trailName, myTrails, myDays):
    trailRows = myTrails[myTrails.trail_name == trailName]
    if trailRows.empty:
        raise ValueError(f"{trailName!r} not found in {MY_TRAILS_CSV}")
    trail = trailRows.iloc[0]
    # my_trails.csv is kept in chronological order, so a row's position in it (not
    # in this script's own alphabetical-by-filename iteration order) is its trip
    # number among every trip recorded - including ones with no GPX/report yet.
    trailNumber = trailRows.index[0] + 1

    dayRows = myDays[myDays.trail_name == trailName].copy()
    if dayRows.empty:
        raise ValueError(f"{trailName!r} has no day rows in {MY_DAYS_CSV}")
    dayRows["date"] = pd.to_datetime(dayRows["date"])
    dayRows = dayRows.sort_values("date")
    dayRows["date"] = dayRows["date"].dt.strftime("%Y-%b-%d")

    titleFig = buildTitlePage(trailName, trail, trailNumber, dayRows)
    detailFig = buildDetailPage(trailName, dayRows)

    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    reportPath = REPORTS_DIR / f"{fileSafeName(trailName)}.pdf"
    with matplotlib.backends.backend_pdf.PdfPages(reportPath) as pdf:
        pdf.savefig(titleFig)
        pdf.savefig(detailFig)
    plt.close(titleFig)
    plt.close(detailFig)

    return reportPath


def main():
    myTrails = pd.read_csv(MY_TRAILS_CSV)
    myDays = pd.read_csv(MY_DAYS_CSV)

    for gpxPath in sorted(GPS_DIR.glob("*.gpx")):
        trailName = gpxPath.stem.replace("_", " ")
        reportPath = buildTrailReport(trailName, myTrails, myDays)
        print(f"Wrote {reportPath}")


if __name__ == "__main__":
    main()
