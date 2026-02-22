# Step-by-Step Logic Flow — EVCS Optimization (Indore)

Use this to understand the pipeline and debug errors. Each step shows **what** happens, **where** in code, and **what can go wrong**.

---

## High-level pipeline

```
main() → STEP 1: Load Data → STEP 2: Hybrid Optimization → STEP 3: Visualize → STEP 4: Output
         (data_loader)        (NSGA-II + Benders)         (visualization)    (CSV, HTML)
```

---

## STEP 1: Load Data (`main.py` → `data_loader.load_all_data()`)

**Goal:** Build `demand_zones`, `candidate_sites`, `distance_matrix`, `grid_nodes` and link sites to grid.

### 1.1 Demand zones (where demand comes from)

**File:** `data_loader.py`

| Condition | What runs | Output |
|-----------|-----------|--------|
| `data.csv` exists in project root | `load_demand_zones_from_ward_data()` | 85 zones (one per ward), demand from **ward_demand_model** (probabilistic future, e.g. 2030) |
| `data.csv` missing | `load_real_demand_zones()` | OSM residential/commercial + fallback neighborhoods; zone count varies |

**Ward path (when `data.csv` exists):**

1. `load_ward_data("data.csv")` → DataFrame with Ward No, Ward Name, LGD Code (85 rows).
2. `get_ward_demand_for_optimization()` in `ward_demand_model.py`:
   - Base demand per ward (log-normal).
   - Growth + EV adoption S-curve → `demand` for target year (e.g. 2030).
3. For each ward: get approximate (lat, lon) via `_ward_name_to_coords(ward_name, ward_no)` (lookup or grid fallback).
4. Build `demand_zones` with: `zone_id`, `latitude`, `longitude`, `demand`, `population`, `ev_density`, `avg_income`, `ward_no`, `ward_name`, `lgd_code`, `target_year`.

**OSM path (when `data.csv` missing):**

1. Fetch OSM: residential/commercial areas for "Indore, Madhya Pradesh, India".
2. For each polygon: centroid (lat, lon), area → population estimate, `ev_density` → `demand = population * ev_density`.
3. If few zones: add hard-coded Indore neighborhoods from `_load_indore_neighborhoods()`.
4. If OSM fails: fallback to `_load_indore_neighborhoods()` only.

**Possible errors:**

- `FileNotFoundError: Ward data file not found` → `data.csv` missing or wrong path when ward path is used.
- `KeyError` on demand_zones columns → downstream expects `demand`, `latitude`, `longitude`; ward path and OSM path both provide these.
- OSM timeout/network → demand zones fallback to neighborhoods; check network/cache.

---

### 1.2 Candidate sites (where stations can be built)

**File:** `data_loader.py` → `load_real_candidate_sites()`

1. OSM: `amenity=parking`, `shop=mall`, `amenity=restaurant`, `amenity=fuel` within city radius.
2. For each feature: centroid (lat, lon), distance from city center; capacity, land_cost, setup_cost, max_price by type.
3. If fewer than 20 sites: add `_get_indore_real_locations()` (known malls, squares, etc.).
4. Result: DataFrame with `site_id`, `latitude`, `longitude`, `capacity`, `setup_cost`, `land_cost`, `max_price`, `site_type`, (optional) `name`.

**Possible errors:**

- No sites → `ValueError: No candidate sites loaded`. Check OSM/cache or fallback list.
- Missing column `total_setup_cost` → NSGA2 uses `setup_cost` if `total_setup_cost` absent.

---

### 1.3 Power grid nodes

**File:** `data_loader.py` → `load_power_grid_nodes()`

1. OSM: `power=substation` or `transformer` near city center.
2. Parse voltage; estimate `available_kw` from voltage level.
3. If none found: `_fallback_grid_nodes()` (5 fixed nodes).

---

### 1.4 Link sites to grid

**File:** `data_loader.py` → `link_sites_to_grid()`

1. BallTree (haversine) from site coordinates to grid coordinates.
2. For each site: nearest grid node → `nearest_grid_id`, `nearest_grid_name`, `grid_voltage_kv`, `grid_available_kw`, `distance_to_grid_km`.
3. `grid_required_kw = capacity * 50` (charger power).  
4. `grid_upgrade_cost = max(0, required - available) * 850` INR/kW.  
5. `total_setup_cost = setup_cost + grid_upgrade_cost`.  
6. `grid_capacity_ok = (available >= required)`.

**Possible errors:**

- `candidate_sites` or `grid_nodes` None/empty → run `load_real_candidate_sites()` and `load_power_grid_nodes()` first (they are called in `load_all_data()`).

---

### 1.5 Distance matrix

**File:** `data_loader.py` → `calculate_distance_matrix()`

1. For each (demand zone i, candidate site j): Haversine distance (km).
2. Shape: `(n_zones, n_sites)`.

**Possible errors:**

- `ValueError: Must generate demand zones and candidate sites first` → call order in `load_all_data()` is wrong or one of them failed earlier.

---

### 1.6 What `load_all_data()` returns

```python
data = {
    'demand_zones': DataFrame,   # zone_id, lat, lon, demand, ...
    'candidate_sites': DataFrame,
    'distance_matrix': ndarray (n_zones × n_sites),
    'city_center': (lat, lon),
    'grid_nodes': DataFrame
}
```

---

## STEP 2: Hybrid Optimization (`main.py` → `HybridOptimizer.solve()`)

**File:** `hybrid_optimizer.py`

**Goal:** Choose which sites to open and at what price to maximize profit while covering demand.

### 2.1 Step 2a: NSGA-II — Pareto-optimal site selections

**File:** `nsga2_optimizer.py` → `NSGA2Optimizer.solve()`

**What it does:** Evolves a **population of binary vectors** (each vector = which sites are selected). Each individual is evaluated on three objectives:

1. **Minimize** total cost (sum of `total_setup_cost` or `setup_cost` of selected sites).
2. **Maximize** coverage: for each zone, if some selected site is within `max_service_distance` (5 km), add that zone’s `demand` to coverage; sum over zones.
3. **Minimize** average distance: among covered zones, average distance from zone to nearest selected site.

**Constraints (enforced in `_repair_individual`):**

- Number of sites between `min_sites` (50) and `max_sites` (min(100, n_sites)). **At least 50 stations** are required.
- Total cost ≤ `budget` (80 Crore INR).

**Flow:**

1. Create DEAP `Individual` (list of 0/1), fitness = (cost, -coverage, avg_distance). Weights = (-1, 1, -1) so DEAP minimizes all three (coverage is negated to “minimize -coverage” = maximize coverage).
2. Initialize population; repair each individual to satisfy budget and site count.
3. For each generation: evaluate, NSGA-II select, crossover, mutate, repair.
4. At the end: non-dominated front = **Pareto-optimal solutions** (list of `{selected_sites, cost, coverage, avg_distance, n_sites}`).

**Possible errors:**

- `KeyError: 'total_setup_cost'` → use `setup_cost` in NSGA2 when `total_setup_cost` not in `candidate_sites` (already handled in code).
- All individuals infeasible (e.g. budget too low) → very high cost/penalty; relax `budget` or `min_sites`.
- `creator.FitnessMulti` / `Individual` already exists → DEAP state from another run; code handles by deleting and recreating.

---

### 2.2 Step 2b: Benders / pricing — optimize price per selection

**File:** `hybrid_optimizer.py` → `optimize_pricing(selected_sites)`

For **each** Pareto solution (up to first 10), we do **not** run full Benders iterations here; we do a **simplified pricing**:

1. For each selected site j:  
   - Sum `demand` over zones i with `distance_matrix[i,j] <= 5`.  
   - `prices[j] = base_price + min(demand_density/1000, 3)`.  
   - Apply `compute_proximity_penalty_factor` (demand dilution when nearby sites compete).  
   - `estimated_served_evs = demand_density * utilization_rate * competition_factor`.  
   - Revenue/cost from kWh and maintenance → annual profit.
2. Aggregate revenue, cost, profit over all selected sites.
3. Return `{prices, revenue, cost, profit}`.

So: **Benders class exists** in `benders_decomposition.py` (subproblem: demand allocation + pricing), but the **main pipeline** uses this simplified pricing in `HybridOptimizer.optimize_pricing()`.

**Possible errors:**

- `selected_sites` all zeros → no selected indices; revenue/cost zero.
- Division by zero if no demand within 5 km → utilization/demand_density checks in code.

---

### 2.3 Step 2c: Select single “best” solution

**File:** `hybrid_optimizer.py` → `_select_best_solution(optimized_solutions)`

1. Take the list of solutions (each has `cost`, `coverage`, `profit`).
2. Normalize each objective to [0, 1].
3. Score = `0.5 * profit_norm + 0.3 * coverage_norm + 0.2 * (1 - cost_norm)`.
4. Return the solution with **maximum score**.

**Possible errors:**

- Empty `optimized_solutions` → `ValueError: No solutions to select from` (e.g. NSGA-II returned no feasible Pareto solutions).

---

### 2.4 What `optimizer.solve()` returns

```python
{
    'best_solution': {
        'selected_sites': ndarray (0/1),
        'prices': ndarray,
        'cost', 'coverage', 'avg_distance', 'revenue', 'profit', 'n_sites'
    },
    'pareto_solutions': [...],
    'convergence_history': [{'gen', 'avg_cost', 'avg_coverage', 'avg_distance'}, ...]
}
```

---

## STEP 3: Visualize (`main.py` → `EVCSVisualizer`)

**File:** `visualization.py`

1. **create_static_map(solution, output_path)** — map with selected sites and labels → e.g. `evcs_map.png`.
2. **plot_objectives(solutions, output_path)** — Pareto front (cost vs coverage, etc.) → e.g. `objectives_tradeoff.png`.
3. **plot_solution_summary(solution, output_path)** — bar/summary of metrics → e.g. `solution_summary.png`.
4. **plot_convergence(history, output_path)** — generations vs fitness → e.g. `convergence_graph.png`.

**Possible errors:**

- Missing `solution['selected_sites']` or `solution['prices']` → KeyError; ensure `best_solution` has these.  
- `contextily` not available → “Using simple coordinate plot” (no basemap); optional.

---

## STEP 4: Output results (`main.py`)

### 4.1 Build per-site metrics and CSV

1. `selected_indices = np.where(best_solution['selected_sites'] == 1)[0]`.
2. For each selected site index j, call **`calculate_site_metrics(...)`** (`site_metrics_calculator.py`):
   - Coverage: sum of `demand` over zones i with `distance_matrix[i,j] <= 5`.
   - Density, profit, price, capacity, setup_cost, grid fields, etc.
   - **Queuing:** `estimate_queuing_time()` returns utilization and **estimated average wait (minutes)** from an M/M/c-style model (arrival rate from served EVs, capacity = chargers, 30 min service time). These are in `utilization` and `estimated_avg_wait_minutes`.
3. Collect rows and write **`optimal_solution.csv`** (includes `utilization`, `estimated_avg_wait_minutes`).

**Possible errors:**

- `calculate_site_metrics` expects `demand_zones` with `demand`, `latitude`, `longitude`; same as data_loader output.  
- Missing `prices` in `best_solution` → code uses `np.ones(...)*10.0` as default.

### 4.2 Fitness log

- If `convergence_history` exists, save to **`fitness_log.csv`**.

### 4.3 HTML report

- `create_html_report('optimal_solution.csv', 'evcs_report.html')` — reads CSV and generates **`evcs_report.html`**.
- If it fails, main() only prints a warning and continues.

---

## Data flow summary (for debugging)

| Stage        | Inputs                          | Outputs / Key structures                    |
|-------------|----------------------------------|--------------------------------------------|
| Data load   | `data.csv` (optional), OSM, city params | `demand_zones`, `candidate_sites`, `distance_matrix`, `grid_nodes` |
| NSGA-II     | `data` (zones, sites, matrix)    | Pareto set of `selected_sites` + cost, coverage, distance |
| Pricing     | Each Pareto `selected_sites`    | `prices`, `revenue`, `profit` per solution |
| Best choice | All optimized solutions         | Single `best_solution`                      |
| Metrics     | `best_solution` + `data`        | `optimal_solution.csv` (per-site metrics)    |
| Report      | `optimal_solution.csv`          | `evcs_report.html`                          |

---

## Where to look when something breaks

| Symptom | Check |
|--------|--------|
| Fewer than 50 stations | NSGA2 `min_sites = 50` and budget (80 Cr); repair adds cheapest sites to meet min. |
| Wrong or zero demand | Demand source: `data.csv` vs OSM in `load_all_data()`; `ward_demand_model` and `target_year`. |
| No candidate sites | OSM in `load_real_candidate_sites()`; fallback `_get_indore_real_locations()`. |
| Infeasible / no solutions | NSGA2: `budget`, `min_sites`, `max_sites`, `_repair_individual`. |
| Bad or NaN profit/revenue | `optimize_pricing`: demand within 5 km, `prices`, `compute_proximity_penalty_factor`. |
| CSV/HTML missing columns | `calculate_site_metrics` return dict; column names in `main.py` when building `solution_rows`. |
| Map/plots wrong or empty | `best_solution` keys; `solution_result['pareto_solutions']`, `solution_result['history']`. |

---

## File roles (quick reference)

| File | Role |
|------|------|
| `main.py` | Entry point; orchestrates load → optimize → visualize → output. |
| `data_loader.py` | Demand zones (ward or OSM), candidate sites, grid, distances. |
| `data.csv` | Ward list (2011); enables ward-based demand. |
| `ward_demand_model.py` | Probabilistic future demand per ward from `data.csv`. |
| `nsga2_optimizer.py` | Multi-objective (cost, coverage, distance) site selection. |
| `hybrid_optimizer.py` | Runs NSGA-II, then pricing, then picks best solution. |
| `benders_decomposition.py` | Subproblem (allocation/pricing); used conceptually; simplified pricing in `hybrid_optimizer`. |
| `site_metrics_calculator.py` | Coverage, density, profit, grid fields for one site. |
| `visualization.py` | Maps and plots. |
| `create_html_report.py` | `optimal_solution.csv` → `evcs_report.html`. |

Using this flow you can trace any error to a step and file and adjust logic or inputs accordingly.
