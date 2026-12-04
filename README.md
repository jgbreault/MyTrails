# MyTrails

MyTrails is a project exploring my personal backpacking statistics, featuring a supervised learning experiment to test whether a trail's distance and elevation gain are good predictors of its difficulty and enjoyment.

## Data

- **`Data/My_Trails/my_trails.csv`** / **`my_trails_simplified.csv`**
    - My 56 completed backpacking trails, one row per trail
- **`Data/My_Days/my_days.csv`** / **`my_days_simplified.csv`**
    - Each trail split into one row per day, on its GPS track's campsites
- **`Data/USA_Trails/alltrails-data.csv`**
    - All 3,195 trails in USA national parks, a Kaggle dataset (no longer available) originally scraped from AllTrails
    - Filtered down to 808 backpacking trails for training since I am only interested in backpacking trails
- **`Data/GPS/`**
    - My raw GPS tracks (Komoot exports), one `.gpx` per trail. Not every trail has one.
- **`Data/Weather/`**
    - Cached hourly temperature and precipitation per trail, fetched from [Open-Meteo](https://open-meteo.com)'s historical archive. For a trail with a GPS track, each hiking hour is sampled at the track position reached by then (assuming a constant pace), and overnight hours are sampled at that night's campsite; a trail with no track just gets every hour at the trailhead's coordinates. Each trail's very first hour's precipitation is null, since it reflects rain from before the trip started.

## `Code/populate_empty_data.py`

Fills in any missing data in `Data/My_Trails/my_trails.csv` and rebuilds the other three CSVs from it:

- Validates that every trail has a name, country, coordinates, and start/end dates
- Fills in `num_days` from the dates if missing (and checks it if not)
- Fills in weather stats from `Data/Weather/<trail>_weather.csv`, fetching and caching it first if missing, then aggregates the hourly data to a daily max/min/total
- Fills in distance/elevation/slope stats from `Data/GPS/<trail>.gpx`, and splits each trail into its daily rows by matching the GPX's campsite waypoints to the track

A trail missing a GPX file is simply skipped for the geospatial stats and daily rows - not every trail has one.

Run it from inside `Code/`, since its paths are relative to that folder.

## Notebooks

- **`Code/my_trails.ipynb`**: statistics and visualizations across my full trail list, the same for the USA national park dataset, and the difficulty/enjoyment prediction experiment below
- **`Code/my_days.ipynb`**: a route map, a distance/elevation/slope profile, and a temperature/precipitation plot, generated both for one named trail and for every trail (saved to `Plots/My_Trails/Single_Trail_Plots/Route_Maps/`, `Plots/My_Trails/Single_Trail_Plots/Distance_Elevation/`, and `Plots/My_Trails/Single_Trail_Plots/Weather/`)

## Plots

![Elevation gain vs. distance by number of days](Plots/My_Trails/Multi_Trail_Plots/MyBackpackingTrailsElevationGainvsDistancebyNumberofDays.png)
![Cumulative distance](Plots/My_Trails/Multi_Trail_Plots/MyBackpackingTrailsCumulativeDistance.png)
![Distance grouped by park](Plots/My_Trails/Multi_Trail_Plots/MyBackpackingTrailsDistancebyPark.png)
![Weather summary](Plots/My_Trails/Multi_Trail_Plots/MyBackpackingTrailsWeatherSummary.png)
![Day count by day of year](Plots/My_Trails/Multi_Trail_Plots/MyBackpackingTrailsDayCountbyDayofYear.png)
![Day count by day of week and month](Plots/My_Trails/Multi_Trail_Plots/MyBackpackingTrailsDayCountbyDayofWeekandMonth.png)
![Trail count by difficulty and enjoyment](Plots/USA_Trails/USABackpackingTrailsTrailCountbyDifficultyandEnjoyment.png)
![Elevation gain vs. distance by difficulty](Plots/USA_Trails/USABackpackingTrailsElevationGainvsDistancebyDifficulty.png)
![Elevation gain vs. distance with estimated difficulty](Plots/My_Trails/Multi_Trail_Plots/MyBackpackingTrailsElevationGainvsDistancewithEstimatedDifficulty.png)

![Example route map](Plots/My_Trails/Single_Trail_Plots/Route_Maps/Laugavegur.png)
![Example distance, elevation, and slope profile](Plots/My_Trails/Single_Trail_Plots/Distance_Elevation/Laugavegur.png)
![Example temperature and precipitation](Plots/My_Trails/Single_Trail_Plots/Weather/Laugavegur.png)

## Machine Learning

**Features:**
- Distance (km)
- Elevation Gain (m)

**Targets:**
- Difficulty (1-7 scale)
- Enjoyment (1-5 scale)

Multicollinearity is considered. Distance and elevation gain have a correlation of 0.87 and a VIF of 3.99, comfortably under the standard threshold of 5–10.

Feature scaling is not needed since none of the candidate models are sensitive to feature magnitude.

For both difficulty and enjoyment, the same procedure is run:

1. **Data Stratification**

    Before splitting the data into an 80% training set and a 20% test set, every trail is assigned to a bin based on its target value. Difficulty has enough trails at each category to stratify on those values directly. However, some low enjoyment categories have very few trails, so its bins are quantile-based to have a similar number of trails rather than the same range.
        
    | Difficulty | Train | Test |
    |:---:|:---:|:---:|
    | 1 | 13 | 3 |
    | 3 | 225 | 56 |
    | 5 | 308 | 78 |
    | 7 | 100 | 25 |
    | **Total** | **646** | **162** |
        
    | Enjoyment | Train | Test |
    |:---:|:---:|:---:|
    | 1–4 | 157 | 39 |
    | 4.5 | 276 | 70 |
    | 5 | 213 | 53 |
    | **Total** | **646** | **162** |

2. **Cross Validation**

    The training data is further divided into 5 folds, built the same stratified way, and every candidate model below is compared on the same folds. The candidate models are:
    - A baseline that predicts the mean
    - Linear regression
    - Random forest
    - Gradient boosting

    The candidates are either highly interpretable, like linear regression, or report a feature importance directly, like random forest and gradient boosting. The random forest and gradient boosting models are each tuned with a grid search.

3. **Model Selection**

    The candidate with the lowest cross-validated RMSE is selected and used to get the final test RMSE and R².

## Results

### Difficulty

| | Baseline | Linear Regression | Random Forest | Gradient Boosting |
|---|---|---|---|---|
| CV RMSE | 1.455 | 1.334 | 1.223 | 1.224 |
| Train R² | 0.000 | 0.171 | 0.360 | 0.377 |

**Best Model:** Random Forest (test RMSE: 1.141, test R²: 0.377)

**Feature Importance:** Distance: 0.07, Elevation Gain: 0.93

**Verdict:** Distance and (especially) elevation gain are good predictors of trail difficulty.

### Enjoyment

| | Baseline | Linear Regression | Random Forest | Gradient Boosting |
|---|---|---|---|---|
| CV RMSE | 0.501 | 0.496 | 0.491 | 0.491 |
| Train R² | 0.000 | 0.036 | 0.138 | 0.118 |

**Best Model:** Random Forest (Test RMSE: 0.550, Test R²: -0.056)

**Feature Importance:** Distance: 0.35, Elevation Gain: 0.65

**Verdict:** Distance and elevation gain are terrible predictors of trail enjoyment.

## Project Structure

```
MyTrails/
├── Code/
│   ├── populate_empty_data.py  # Fills in missing trail/day data and rebuilds the CSVs below
│   ├── my_trails.ipynb         # Stats, visualizations, and the ML experiment
│   └── my_days.ipynb           # Per-day route/elevation/weather plots, one trail and all trails
├── Data/
│   ├── My_Trails/
│   │   ├── my_trails.csv       # My own completed backpacking trails
│   │   └── my_trails_simplified.csv
│   ├── My_Days/
│   │   ├── my_days.csv         # Each trail split into one row per day
│   │   └── my_days_simplified.csv
│   ├── USA_Trails/
│   │   └── alltrails-data.csv  # USA national park trail dataset (AllTrails)
│   ├── Weather/                # Cached hourly weather per trail
│   └── GPS/                    # My raw GPS tracks (.gpx)
├── Plots/                      # Generated plots
│   ├── My_Trails/
│   │   ├── Multi_Trail_Plots/
│   │   └── Single_Trail_Plots/
│   │       ├── Route_Maps/
│   │       ├── Distance_Elevation/
│   │       └── Weather/
│   └── USA_Trails/
└── README.md
```
