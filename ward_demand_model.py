"""
Probabilistic future demand model for Indore wards (2011 base data).

Uses real ward data from data.csv (2011) and projects EV charging demand
to a target year using:
- Population/vehicle growth assumptions
- EV adoption S-curve (probabilistic)
- Ward-level variation (random factor)
"""

import os
import numpy as np
import pandas as pd
from typing import Optional, Tuple

# Default paths
DATA_CSV_PATH = os.path.join(os.path.dirname(__file__), "data.csv")


def load_ward_data(csv_path: str = DATA_CSV_PATH) -> pd.DataFrame:
    """
    Load Indore ward reference data (Ward No, Ward Name, LGD Code).
    """
    if not os.path.isfile(csv_path):
        raise FileNotFoundError(f"Ward data not found: {csv_path}")
    df = pd.read_csv(csv_path)
    for col in ["Ward No", "Ward Name", "LGD Code"]:
        if col not in df.columns:
            raise ValueError(f"data.csv must contain column: {col}")
    return df


def project_future_demand(
    ward_df: pd.DataFrame,
    base_year: int = 2011,
    target_year: int = 2030,
    base_ev_per_ward_mean: float = 3.0,
    base_ev_per_ward_std: float = 2.0,
    annual_growth_rate: float = 0.12,
    ev_adoption_saturation: float = 0.15,
    random_seed: Optional[int] = None,
) -> pd.DataFrame:
    """
    Project EV demand per ward from base year to target year using a probabilistic model.

    Model:
    - Base demand (2011): log-normal per ward to reflect heterogeneity.
    - Growth: compound annual growth rate (CAGR) for vehicle/population.
    - EV adoption: S-curve (logistic) from low penetration in 2011 to higher by target year.
    - Ward-level noise: multiplicative log-normal factor for uncertainty.

    Parameters
    ----------
    ward_df : pd.DataFrame
        Must have columns: Ward No, Ward Name, LGD Code
    base_year : int
        Base year of ward data (2011).
    target_year : int
        Target year for future demand.
    base_ev_per_ward_mean : float
        Mean base EVs per ward in base year (before scaling).
    base_ev_per_ward_std : float
        Std of base EVs per ward (log-normal scale).
    annual_growth_rate : float
        Annual growth rate (e.g. 0.12 = 12%).
    ev_adoption_saturation : float
        Approximate EV share of vehicles at saturation (e.g. 0.15 = 15%).
    random_seed : int, optional
        For reproducibility.

    Returns
    -------
    pd.DataFrame
        Columns: Ward No, Ward Name, LGD Code, demand_2011, demand_future, target_year
    """
    if random_seed is not None:
        np.random.seed(random_seed)

    n_wards = len(ward_df)
    years_ahead = max(0, target_year - base_year)

    # Base demand per ward (2011): probabilistic, positive
    log_mu = np.log(base_ev_per_ward_mean + 1e-6)
    log_sigma = np.log(1 + base_ev_per_ward_std / (base_ev_per_ward_mean + 1e-6))
    demand_2011 = np.random.lognormal(log_mu, log_sigma, size=n_wards)
    demand_2011 = np.maximum(demand_2011, 0.1)

    # Growth factor (CAGR) over years
    growth_factor = (1.0 + annual_growth_rate) ** years_ahead

    # EV adoption S-curve: low in 2011, ramps up by target year
    # Logistic: adoption(t) = L / (1 + exp(-k*(t - t0)))
    # Normalize so adoption in base_year is ~0.02 and by target_year approaches ev_adoption_saturation
    t_base = 0
    t_target = years_ahead
    # At t=0 (2011): ~2% adoption; at t=years_ahead: ~ev_adoption_saturation
    L = ev_adoption_saturation
    k = 0.25
    t0 = years_ahead * 0.5
    adoption_2011 = L / (1 + np.exp(-k * (t_base - t0)))
    adoption_future = L / (1 + np.exp(-k * (t_target - t0)))
    adoption_2011 = max(adoption_2011, 0.01)
    adoption_ratio = adoption_future / adoption_2011

    # Future demand: base * growth * EV adoption ratio * ward-level noise
    ward_noise = np.random.lognormal(0, 0.15, size=n_wards)
    demand_future = demand_2011 * growth_factor * adoption_ratio * ward_noise
    demand_future = np.maximum(demand_future, 0.1)

    out = ward_df[["Ward No", "Ward Name", "LGD Code"]].copy()
    out["demand_2011"] = np.round(demand_2011, 4)
    out["demand_future"] = np.round(demand_future, 4)
    out["target_year"] = target_year
    return out


def get_ward_demand_for_optimization(
    csv_path: str = DATA_CSV_PATH,
    target_year: int = 2030,
    random_seed: Optional[int] = 42,
    **kwargs,
) -> pd.DataFrame:
    """
    Load data.csv, run probabilistic future demand model, return ward-level demand
    for use in optimization (columns: Ward No, Ward Name, LGD Code, demand, demand_2011, target_year).
    """
    ward_df = load_ward_data(csv_path)
    projected = project_future_demand(
        ward_df,
        target_year=target_year,
        random_seed=random_seed,
        **kwargs,
    )
    # Rename for consistency: demand = demand_future
    projected = projected.rename(columns={"demand_future": "demand"})
    return projected


def get_data_csv_path() -> str:
    """Return default path to data.csv for use by data_loader."""
    return DATA_CSV_PATH
