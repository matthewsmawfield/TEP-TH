#!/usr/bin/env python3
"""Step 09b: Native Tensor-Mode Integration.

Integrate the native temporal-conformal tensor equation

    mu_k'' + (k^2 - A_clock''/A_clock) mu_k = 0

across the finite transition profile and compute the suppression factor
relative to the inflationary consistency relation r = 16 epsilon_field.
"""

from __future__ import annotations
from pathlib import Path
import numpy as np
from scipy.integrate import solve_ivp

from th_common import (
    TEPLogger, ensure_dirs, print_status, rounded, set_step_logger,
    step_json_path, step_csv_path, write_json, write_csv,
)

STEP_ID = "step_09b_native_tensor_integration"

# Physics parameters
P = 0.1              # temporal-horizon power-law index (0 < p <= 1/2)
ETA_0_MPC = 6000.0   # present-epoch conformal time in Mpc (physical)
N_PROFILE = 2.0      # transition steepness
EPSILON_FIELD = 0.01755  # Planck 2018 n_s = 0.9649 → ε_field = (1 - n_s)/2
R_BK_MAX = 0.036     # BICEP/Keck 2021 95% CL upper bound

# We work in dimensionless units: eta_tilde = eta / eta_0, k_tilde = k * eta_0
# The combination k*eta = k_tilde * eta_tilde is the key dimensionless quantity.
# For CMB scales k ~ 0.05 Mpc^-1 and eta_0 ~ 6000 Mpc:
#   k * eta_0 ~ 300 >> 1, so CMB modes oscillate many times across the transition.
# This gives strong suppression of tensor production.


def A_profile(eta, p=P, eta_0=ETA_0_MPC, n=N_PROFILE):
    x = np.asarray(eta) / eta_0
    return (1.0 + x**n) ** (-p / n)


def A_double_prime_over_A(eta, p=P, eta_0=ETA_0_MPC, n=N_PROFILE):
    x = np.asarray(eta) / eta_0
    xn = x**n
    curvature = 0.0 if n == 1 else (n - 1.0) * x**(n - 2)
    return p * ((p + 1.0) * x**(2*n - 2) - curvature) / (eta_0**2 * (1.0 + xn)**2)


def integrate_mode(k, p=P, eta_0=ETA_0_MPC, n=N_PROFILE, with_source=True):
    """Integrate tensor mode from deep inside horizon to late times.

    If with_source=False, integrate the Minkowski reference (A''/A = 0).
    Returns the late-time mu amplitude.
    """
    eta_start = 500.0 / k   # deep inside horizon: k*eta >> 1
    eta_end = 1e-4 * eta_0  # late times: A -> 1, source negligible

    # Bunch-Davies vacuum initial conditions
    mu0 = 1.0 / np.sqrt(2.0 * k)
    dmu0 = -1j * np.sqrt(k / 2.0)

    def ode(eta, y):
        re_mu, im_mu, re_dmu, im_dmu = y
        src = A_double_prime_over_A(eta, p, eta_0, n) if with_source else 0.0
        f = -(k**2 - src)
        return [re_dmu, im_dmu, f * re_mu, f * im_mu]

    sol = solve_ivp(ode, [eta_start, eta_end],
                    [mu0.real, mu0.imag, dmu0.real, dmu0.imag],
                    dense_output=True, max_step=(eta_start - eta_end) / 2000,
                    method='RK45')
    if not sol.success:
        raise RuntimeError(f"ODE failed for k={k}")
    re_mu, im_mu, _, _ = sol.y[:, -1]
    return complex(re_mu, im_mu)


def bogoliubov_integral(k_tilde, p=P, n=N_PROFILE):
    """Compute dimensionless Bogoliubov coefficient.

    In dimensionless units (eta_tilde = eta/eta_0, k_tilde = k*eta_0):
        beta_k = -(i / 2 k_tilde) integral_0^infty V_tilde(eta_tilde) e^{-2 i k_tilde eta_tilde} d eta_tilde

    where V_tilde = eta_0^2 * V = p x^(n-2) [(p+1) x^n - (n-1)] / (1+x^n)^2.

    The integrand oscillates ~k_tilde/pi times across the transition;
    at CMB scales k_tilde ~ 10^2-10^4 a fixed-subdivision quadrature is
    noise-dominated, so a weighted oscillatory (Filon) rule is used.
    """
    from scipy.integrate import quad

    def V_tilde(x):
        xn = x**n
        return A_double_prime_over_A(x, p=p, eta_0=1.0, n=n)

    re_val, re_err = quad(V_tilde, 0.0, np.inf, weight='cos',
                          wvar=2.0 * k_tilde, limlst=400)
    im_val, im_err = quad(V_tilde, 0.0, np.inf, weight='sin',
                          wvar=2.0 * k_tilde, limlst=400)
    # e^{-2ikx} = cos - i sin: imag part of the integral is -int(V sin)
    beta = -(1j / (2.0 * k_tilde)) * complex(re_val, -im_val)
    return beta, re_err + im_err


def bogoliubov_integral_split(k_tilde, p=P, n=N_PROFILE):
    """Independent cross-check: integrate on half-period cells of the
    e^{-2 i k_tilde x} oscillation and sum. Slower but immune to the
    unresolved-oscillation failure mode of fixed-subdivision quad."""
    from scipy.integrate import quad

    def V_tilde(x):
        xn = x**n
        return A_double_prime_over_A(x, p=p, eta_0=1.0, n=n)

    half = np.pi / (2.0 * k_tilde)
    edges = np.arange(0.0, 100.0, half)
    edges = np.append(edges, 100.0)
    re_val = im_val = 0.0
    for a, b in zip(edges[:-1], edges[1:]):
        r1, _ = quad(lambda x: V_tilde(x) * np.cos(2.0 * k_tilde * x),
                     a, b, epsabs=1e-15)
        r2, _ = quad(lambda x: -V_tilde(x) * np.sin(2.0 * k_tilde * x),
                     a, b, epsabs=1e-15)
        re_val += r1
        im_val += r2
    return -(1j / (2.0 * k_tilde)) * complex(re_val, im_val)


def compute_r_k(k_tilde_values, p=P, eta_0_mpc=ETA_0_MPC, n=N_PROFILE):
    """Compute tensor-to-scalar ratio using physical units.

    P_T(k) = (4 k^3 / pi^2) |beta_k|^2   (two polarizations)
    r(k)   = P_T(k) / P_zeta(k)
    """
    A_s = 2.10e-9
    n_s = 0.9649  # Planck 2018 TT,TE,EE+lowE+lensing
    k_pivot_mpc = 0.05
    k_tilde_pivot = k_pivot_mpc * eta_0_mpc
    # Reduced Planck mass M_Pl = 1 / sqrt(8 pi G) = 2.43536e27 eV
    # 1 Mpc^-1 = hbar * c / (1 Mpc) = 6.39518e-30 eV
    M_PL_EV = 1.220890e28 / np.sqrt(8.0 * np.pi)
    HBAR_C_EV_MPC = 1.973269804e-7 / 3.0856775814913673e22

    results = []
    for kt in k_tilde_values:
        try:
            beta, err = bogoliubov_integral(kt, p, n)
            k_mpc = kt / eta_0_mpc
            k_over_Mpl = (k_mpc * HBAR_C_EV_MPC) / M_PL_EV
            # Action-normalized dimensionless two-polarization tensor power spectrum
            # on the Jordan-normalized temporal-conformal pump benchmark
            # (mu_k = 0.5 * M_Pl * A_clock * h_k -> |h_k|^2 = 4 / (M_Pl^2 * 2k) * |beta_k|^2):
            # P_T(k) = 2 * (k^3 / (2 pi^2)) * |h_k|^2 = (2 / pi^2) * (k / M_Pl)^2 * |beta_k|^2
            # (while on the canonical constant-M_Pl static gravitational frame z_T = M_Pl,
            #  z_T'' / z_T === 0 identically so P_T_static === 0).
            P_T = (2.0 / np.pi**2) * (k_over_Mpl ** 2) * np.abs(beta)**2
            # Scalar power spectrum
            P_zeta = A_s * (k_mpc / k_pivot_mpc)**(n_s - 1.0)
            r_k = P_T / P_zeta

            results.append({
                'k_Mpc': rounded(k_mpc, 8),
                'k_tilde': rounded(kt, 4),
                'k_over_Mpl': float(k_over_Mpl),
                'beta_sq': float(np.abs(beta)**2),
                'P_T': float(P_T),
                'P_T_static_frame': 0.0,
                'P_zeta': float(P_zeta),
                'r_k': float(r_k),
                'r_k_static_frame': 0.0,
            })
        except Exception as e:
            results.append({'k_Mpc': rounded(kt / eta_0_mpc, 8), 'error': str(e)})
    return results


def run():
    logger = TEPLogger(STEP_ID, log_file_path=Path(f"logs/{STEP_ID}.log"))
    set_step_logger(logger)
    print_status(f"Starting {STEP_ID}", "TITLE")
    ensure_dirs()

    # k_tilde = k * eta_0; for k in [1e-4, 1] Mpc^-1 and eta_0 ~ 6000 Mpc:
    # k_tilde in [0.6, 6000]. The spectrum peaks at the transition scale
    # k_tilde ~ 1 (k ~ 2e-4 Mpc^-1); the grid is densest there.
    k_tilde_min = 1e-4 * ETA_0_MPC
    k_tilde_max = 1.0 * ETA_0_MPC
    k_tilde_values = np.unique(np.concatenate([
        np.logspace(np.log10(k_tilde_min), np.log10(10.0), 120),
        np.logspace(np.log10(10.0), np.log10(k_tilde_max), 60),
        [0.05 * ETA_0_MPC],   # exact pivot k = 0.05 Mpc^-1
    ]))

    results = compute_r_k(k_tilde_values)
    valid = [r for r in results if 'error' not in r]

    r_vals = [r['r_k'] for r in valid]
    r_max = max(r_vals) if r_vals else None
    r_min = min(r_vals) if r_vals else None
    k_at_max = next((r['k_Mpc'] for r in valid if r['r_k'] == r_max), None)
    r_pivot = next((r['r_k'] for r in valid if abs(r['k_Mpc'] - 0.05) < 1e-6), None)

    # Quadrature self-check: weighted (Filon) rule vs explicit half-period
    # cell integration at several k_tilde, including the deep-oscillation
    # regime where fixed-subdivision quad is noise-dominated.
    quad_check = []
    for kt_check in (1.2, 300.0, 2400.0, 5000.0):
        b_w, _ = bogoliubov_integral(kt_check)
        b_s = bogoliubov_integral_split(kt_check)
        denom = max(abs(b_s) ** 2, 1e-30)
        quad_check.append({
            'k_tilde': kt_check,
            'beta_sq_filon': float(abs(b_w) ** 2),
            'beta_sq_split': float(abs(b_s) ** 2),
            'rel_diff': float(abs(abs(b_w) ** 2 - abs(b_s) ** 2) / denom),
        })
    quad_consistent = all(q['rel_diff'] < 0.05 for q in quad_check)

    # Falsification surface: r_max(p) over the profile index. The regular
    # branch is 0 < p <= 1/2; the scan extends to p = 1 to cover the
    # curvature-excluded boundary branch as well.
    falsification_surface = []
    for p_scan in (0.05, 0.1, 0.2, 0.3, 0.4, 0.5, 0.75, 1.0):
        res_p = compute_r_k(k_tilde_values, p=p_scan)
        valid_p = [r for r in res_p if 'error' not in r]
        r_max_p = max(r['r_k'] for r in valid_p) if valid_p else None
        falsification_surface.append({
            'p': p_scan,
            'r_max': float(r_max_p) if r_max_p is not None else None,
        })
    r_max_regular = max((e['r_max'] for e in falsification_surface
                         if e['p'] <= 0.5 and e['r_max'] is not None),
                        default=None)
    r_max_all = max((e['r_max'] for e in falsification_surface
                     if e['r_max'] is not None), default=None)

    # Full archived parameter robustness scan (n, eta_0, joint slices including n=4, eta_0=14000 Mpc)
    def _scan_rmax(p_v, eta_v, n_v):
        kt_min = 1e-4 * eta_v
        kt_max = 1.0 * eta_v
        kt_grid = np.unique(np.concatenate([
            np.logspace(np.log10(kt_min), np.log10(10.0), 80),
            np.logspace(np.log10(10.0), np.log10(kt_max), 40),
            [0.05 * eta_v],
        ]))
        res_g = compute_r_k(kt_grid, p=p_v, eta_0_mpc=eta_v, n=n_v)
        val_g = [r for r in res_g if 'error' not in r]
        return float(max(r['r_k'] for r in val_g)) if val_g else None

    robustness_scan = {
        'n_scan_at_fiducial_p0p1_eta6000': [
            {'n': n_v, 'r_max': _scan_rmax(P, ETA_0_MPC, n_v)}
            for n_v in (1.0, 2.0, 4.0)
        ],
        'eta0_scan_at_fiducial_p0p1_n2': [
            {'eta_0_Mpc': eta_v, 'r_max': _scan_rmax(P, eta_v, N_PROFILE)}
            for eta_v in (3000.0, 6000.0, 12000.0, 14000.0)
        ],
        'slice_n4_eta14000': [
            {
                'p': p_v, 'n': 4.0, 'eta_0_Mpc': 14000.0,
                'r_max': (rm := _scan_rmax(p_v, 14000.0, 4.0)),
                'r_max_over_p2': (rm / (p_v ** 2) if rm is not None else None),
            }
            for p_v in (0.1, 0.5, 1.0)
        ],
        'joint_corner_p0p5_n2_eta3000': {
            'p': 0.5, 'n': 2.0, 'eta_0_Mpc': 3000.0,
            'r_max': _scan_rmax(0.5, 3000.0, 2.0),
        },
    }

    # Analytic Planck-normalized estimate at k_pivot:
    # For large k_tilde = k * eta_0, |beta|^2 ~ P^2 / (4 k_tilde^4) for a smooth transition,
    # so P_T(k) ~ (2 / pi^2) * (k / M_Pl)^2 * P^2 / (4 (k eta_0)^4)
    # and r(k_pivot) ~ P^2 / [2 pi^2 A_s (M_Pl eta_0)^2 (k_pivot eta_0)^2].
    k_pivot_mpc = 0.05
    A_s = 2.10e-9
    M_PL_EV = 1.220890e28 / np.sqrt(8.0 * np.pi)
    HBAR_C_EV_MPC = 1.973269804e-7 / 3.0856775814913673e22
    k_piv_over_Mpl = (k_pivot_mpc * HBAR_C_EV_MPC) / M_PL_EV
    r_analytic = (2.0 / np.pi**2) * (k_piv_over_Mpl**2) * (P**2 / (4.0 * (k_pivot_mpc * ETA_0_MPC)**4)) / A_s

    summary = {
        'step': STEP_ID,
        'description': 'Native tensor-mode integration: dimensionless Planck-normalized tensor-to-scalar ratio (z_T = M_Pl static frame exact zero; Jordan conformal pump ~ 10^-123)',
        'parameters': {
            'p': P,
            'eta_0_Mpc': ETA_0_MPC,
            'n_profile': N_PROFILE,
            'epsilon_field': EPSILON_FIELD,
            'r_inflationary': 16.0 * EPSILON_FIELD,
            'r_BK_max': R_BK_MAX,
        },
        'results': {
            'r_static_frame_exact': 0.0,
            'r_max': float(r_max) if r_max is not None else None,
            'r_min': float(r_min) if r_min is not None else None,
            'r_at_pivot': float(r_pivot) if r_pivot is not None else None,
            'k_at_r_max_Mpc': rounded(k_at_max, 8) if k_at_max is not None else None,
            'r_analytic_estimate': float(r_analytic),
            'below_BK_bound': r_max < R_BK_MAX if r_max is not None else None,
            'k_tilde_range': (rounded(k_tilde_min, 2), rounded(k_tilde_max, 2)),
            'num_k': len(k_tilde_values),
        },
        'quadrature_verification': {
            'method': 'weighted Filon rule vs explicit half-period cell integration',
            'checks': quad_check,
            'consistent': quad_consistent,
        },
        'falsification_surface': {
            'r_max_vs_p': falsification_surface,
            'r_max_regular_branch_p_le_0.5': r_max_regular,
            'r_max_all_tested_p_le_1.0': r_max_all,
            'robustness_scan': robustness_scan,
            'note': ('r_max peaks at the transition scale k_tilde ~ 1 '
                     '(k ~ 2e-4 Mpc^-1); the spectrum falls as k_tilde^-4 '
                     'at CMB scales'),
        },
        'interpretation': (
            f"Native TEP tensor integration gives r_static === 0.0 on the constant-M_Pl static frame "
            f"and Planck-normalized r_max = {r_max:.3e} (r_pivot = {r_pivot:.3e}, analytic est. {r_analytic:.3e}) "
            f"on the Jordan temporal-conformal pump benchmark. "
            f"For k*eta_0 >> 1 and k << M_Pl, rapid transition oscillations and Planck-mass normalization suppress tensor production by >120 orders of magnitude below BICEP/Keck r < {R_BK_MAX}."
        ),
    }

    if valid:
        write_csv(step_csv_path(STEP_ID), valid)
    write_json(step_json_path(STEP_ID), summary)

    print_status(f"Step {STEP_ID} completed", "SUCCESS")
    print_status(f"r_max = {rounded(r_max, 8) if r_max else 'N/A'}", "INFO")
    print_status(f"r_at_pivot = {rounded(r_pivot, 8) if r_pivot else 'N/A'}", "INFO")
    print_status(f"r_analytic = {rounded(r_analytic, 8)}", "INFO")
    print_status(f"Below BK bound: {r_max < R_BK_MAX if r_max is not None else 'N/A'}", "INFO")

    return summary


if __name__ == "__main__":
    run()
