"""stats_guard.py v6: deterministic descriptive and two-group statistics.

Python 3.9+, standard library only. Methods are limited to the cases documented
in SKILL.md; this module does not select methods or validate design assumptions.
Intermediate values that cannot be represented as finite doubles raise
ValueError instead of returning inf or NaN. paired_t validates every nonmissing
partner before classifying a pair as missing.
"""
from math import erfc, exp, fsum, isfinite, isinf, lgamma, log, sqrt
import random


def _valid_alpha(alpha):
    if type(alpha) is bool or type(alpha) not in (int, float) or not (0 < alpha < 1):
        raise ValueError('alpha must satisfy 0 < alpha < 1')


def _number(x, where):
    if type(x) is bool or type(x) not in (int, float):
        raise ValueError(f'{where}: number expected')
    try:
        as_float = float(x)
    except OverflowError:
        raise ValueError(f'{where}: finite number expected')
    if not isfinite(as_float):
        raise ValueError(f'{where}: finite number expected')
    return x


def _finite(x, label):
    try:
        as_float = float(x)
    except OverflowError:
        raise ValueError(f'{label}: not representable as a finite double')
    if not isfinite(as_float):
        raise ValueError(f'{label}: not representable as a finite double')
    return x


def _clean_values(xs, name='values'):
    if type(xs) not in (list, tuple):
        raise ValueError(f'{name}: list or tuple required')
    values, missing = [], 0
    for i, x in enumerate(xs):
        if x is None:
            missing += 1
        else:
            values.append(_number(x, f'{name}[{i}]'))
    return values, missing


def _quantile_sorted(values, p):
    n = len(values)
    if n == 0:
        raise ValueError('quantile of empty sequence')
    h = (n - 1) * p
    lo = int(h)
    hi = min(lo + 1, n - 1)
    frac = h - lo
    if hi == lo:
        return _finite(values[lo], 'quantile')
    return _finite(values[lo] * (1.0 - frac) + values[hi] * frac, 'quantile')


def _mean_var(xs):
    n = len(xs)
    if n < 2:
        raise ValueError('at least two observations required')
    mean = _finite(fsum(x / n for x in xs), 'mean')
    dev = [x - mean for x in xs]
    if not all(isfinite(d) for d in dev):
        raise ValueError('deviation: not representable as a finite double')
    var = _finite(fsum(d * d for d in dev) / (n - 1), 'variance')
    return mean, var


def _sample_skewness(values, mean):
    """Adjusted Fisher-Pearson G1; None for n<3 or zero variance."""
    n = len(values)
    if n < 3:
        return None
    dev = [x - mean for x in values]
    if not all(isfinite(d) for d in dev):
        return None
    scale = max(abs(d) for d in dev)
    if scale == 0:
        return None
    z = [d / scale for d in dev]
    m2 = fsum(v * v for v in z) / n
    if m2 == 0:
        return None
    m3 = fsum(v * v * v for v in z) / n
    g1 = m3 / (m2 ** 1.5)
    if g1 == 0:
        return 0.0
    return _finite(sqrt(n * (n - 1)) / (n - 2) * g1, 'skewness')


def _sample_kurtosis(values, mean):
    """Adjusted Fisher excess kurtosis G2; None for n<4 or zero variance."""
    n = len(values)
    if n < 4:
        return None
    dev = [x - mean for x in values]
    if not all(isfinite(d) for d in dev):
        return None
    scale = max(abs(d) for d in dev)
    if scale == 0:
        return None
    z = [d / scale for d in dev]
    m2 = fsum(v * v for v in z) / n
    if m2 == 0:
        return None
    m4 = fsum(v ** 4 for v in z) / n
    value = ((n - 1) / ((n - 2) * (n - 3))) * (
        (n + 1) * m4 / (m2 * m2) - 3 * (n - 1))
    return _finite(value, 'kurtosis')


def describe(xs):
    """Return count, missingness, location, spread, shape and quantiles."""
    values, missing = _clean_values(xs)
    n = len(values)
    out = {
        'total': len(xs), 'n': n, 'missing': missing, 'mean': None,
        'sd': None, 'median': None, 'q1': None, 'q3': None,
        'min': None, 'max': None, 'skewness': None, 'kurtosis': None,
        'quantile_method': 'sorted zero-based linear interpolation (n-1)p',
        'skewness_method': 'adjusted Fisher-Pearson G1; None if n<3 or zero variance',
        'kurtosis_method': 'adjusted Fisher excess kurtosis G2; None if n<4 or zero variance',
    }
    if n == 0:
        return out
    ordered = sorted(values)
    out.update(
        mean=_finite(fsum(x / n for x in values), 'mean'),
        median=_quantile_sorted(ordered, 0.5),
        q1=_quantile_sorted(ordered, 0.25),
        q3=_quantile_sorted(ordered, 0.75),
        min=ordered[0], max=ordered[-1],
    )
    if n >= 2:
        mean, var = _mean_var(values)
        out['mean'] = mean
        out['sd'] = _finite(sqrt(var), 'standard deviation')
        out['skewness'] = _sample_skewness(values, mean)
        out['kurtosis'] = _sample_kurtosis(values, mean)
    return out


def _betacf(a, b, x):
    max_iter, eps, fpmin = 500, 3e-14, 1e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < fpmin:
        d = fpmin
    d = 1.0 / d
    h = d
    for m in range(1, max_iter + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            return h
    raise ValueError('incomplete beta continued fraction did not converge')


def _betai(a, b, x):
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    front = exp(lgamma(a + b) - lgamma(a) - lgamma(b) +
                a * log(x) + b * log(1.0 - x))
    if x < (a + 1.0) / (a + b + 2.0):
        return front * _betacf(a, b, x) / a
    return 1.0 - front * _betacf(b, a, 1.0 - x) / b


def _t_two_sided_p(t, df):
    if not (df > 0):
        raise ValueError('positive degrees of freedom required')
    if t == 0:
        return 1.0
    if isinf(df) or df > 1e14:
        return erfc(abs(t) / sqrt(2.0))
    x = df / (df + t * t)
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return erfc(abs(t) / sqrt(2.0))
    p = _betai(df / 2.0, 0.5, x)
    if p <= 0.0:
        return 0.0
    if p >= 1.0:
        return 1.0
    return p


def _t_cdf(t, df):
    two_sided = _t_two_sided_p(t, df)
    return 1.0 - two_sided / 2.0 if t >= 0 else two_sided / 2.0


def t_critical(confidence, df):
    """Two-sided Student t critical value for a central confidence interval."""
    if type(confidence) is bool or type(confidence) not in (int, float) or not (0 < confidence < 1):
        raise ValueError('confidence must satisfy 0 < confidence < 1')
    if type(df) is bool or type(df) not in (int, float) or not (df > 0):
        raise ValueError('positive degrees of freedom required')
    target = 0.5 + confidence / 2.0
    lo, hi = 0.0, 1.0
    while _t_cdf(hi, df) < target:
        hi *= 2.0
        if hi > 1e8:
            raise ValueError('t critical value search failed')
    for _ in range(120):
        mid = (lo + hi) / 2.0
        if _t_cdf(mid, df) < target:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def _nct_cdf(t, df, nc):
    """Noncentral t CDF using the Poisson-incomplete-beta series."""
    if type(df) is bool or type(df) not in (int, float) or not (df > 0):
        raise ValueError('positive degrees of freedom required')
    if not isfinite(t) or not isfinite(nc):
        raise ValueError('finite t and noncentrality required')
    if t == 0.0:
        return 0.5 * erfc(nc / sqrt(2.0))
    if t < 0.0:
        return 1.0 - _nct_cdf(-t, df, -nc)
    tt = t * t
    if not isfinite(tt):
        return 1.0
    x = tt / (tt + df)
    if x <= 0.0:
        return 0.5 * erfc(nc / sqrt(2.0))
    if x >= 1.0:
        return 1.0
    half_df = df / 2.0
    if nc == 0.0:
        return 0.5 + 0.5 * _betai(0.5, half_df, x)
    lam = nc * nc / 2.0
    if lam == 0.0:
        return 0.5 + 0.5 * _betai(0.5, half_df, x)
    if not isfinite(lam):
        return 0.0 if nc > 0.0 else 1.0
    loglam = log(lam)
    root = sqrt(lam)
    j0 = max(0, int(lam - 10.0 * root - 50.0))
    j1 = int(lam + 10.0 * root + 50.0)
    if j1 - j0 > 20000:
        raise ValueError('noncentral t series too large')
    base = 0.5 * erfc(nc / sqrt(2.0))
    log_q_scale = log(abs(nc) / sqrt(2.0))
    total = 0.0
    for j in range(j0, j1 + 1):
        logp = -lam + j * loglam - lgamma(j + 1)
        logq = -lam + j * loglam + log_q_scale - lgamma(j + 1.5)
        if logp > 700.0 or logq > 700.0:
            raise ValueError('noncentral t term overflow')
        p = exp(logp) if logp > -745.0 else 0.0
        q = exp(logq) if logq > -745.0 else 0.0
        if nc < 0.0:
            q = -q
        if p == 0.0 and q == 0.0:
            continue
        total += p * _betai(j + 0.5, half_df, x)
        if q != 0.0:
            total += q * _betai(j + 1.0, half_df, x)
    value = base + 0.5 * total
    if value < 0.0:
        if value > -1e-12:
            return 0.0
        raise ValueError('noncentral t cdf out of range')
    if value > 1.0:
        if value < 1.0 + 1e-12:
            return 1.0
        raise ValueError('noncentral t cdf out of range')
    return value


def _nct_root(t, df, target):
    if not (0.0 < target < 1.0):
        raise ValueError('target probability must be in (0, 1)')
    a, b = -1.0, 1.0
    fa = _nct_cdf(t, df, a)
    fb = _nct_cdf(t, df, b)
    for _ in range(80):
        if fa >= target:
            break
        a *= 2.0
        if not isfinite(a) or abs(a) > 1e6:
            raise ValueError('noncentral t lower bracket failed')
        fa = _nct_cdf(t, df, a)
    else:
        raise ValueError('noncentral t lower bracket failed')
    for _ in range(80):
        if fb <= target:
            break
        b *= 2.0
        if not isfinite(b) or abs(b) > 1e6:
            raise ValueError('noncentral t upper bracket failed')
        fb = _nct_cdf(t, df, b)
    else:
        raise ValueError('noncentral t upper bracket failed')
    if a >= b:
        raise ValueError('invalid noncentral t bracket')
    for _ in range(80):
        mid = (a + b) / 2.0
        if mid == a or mid == b:
            break
        if _nct_cdf(t, df, mid) >= target:
            a = mid
        else:
            b = mid
    return (a + b) / 2.0


def mean_ci(xs, alpha=0.05):
    """One-sample t interval for a mean; refuses zero sample variance."""
    _valid_alpha(alpha)
    values, missing = _clean_values(xs)
    n = len(values)
    if n < 2:
        raise ValueError('at least two observations required')
    mean, var = _mean_var(values)
    sd = _finite(sqrt(var), 'standard deviation')
    if sd == 0:
        raise ValueError('zero sample standard deviation; t interval undefined')
    se = sd / sqrt(n)
    df = n - 1
    crit = t_critical(1.0 - alpha, df)
    half = _finite(crit * se, 'confidence half-width')
    low, high = _finite(mean - half, 'ci_low'), _finite(mean + half, 'ci_high')
    return {
        'n': n, 'missing': missing, 'mean': mean, 'sd': sd, 'se': se,
        'df': df, 'confidence': 1.0 - alpha,
        'ci_low': low, 'ci_high': high,
        'method': 'one-sample t interval',
    }


def welch(a, b, alpha=0.05):
    """Independent two-group mean difference a-b with Welch inference."""
    _valid_alpha(alpha)
    first, miss_a = _clean_values(a, 'a')
    second, miss_b = _clean_values(b, 'b')
    na, nb = len(first), len(second)
    if na < 2 or nb < 2:
        raise ValueError('each group requires at least two observations')
    ma, va = _mean_var(first)
    mb, vb = _mean_var(second)
    via, vib = va / na, vb / nb
    total = via + vib
    if not isfinite(total) or total <= 0:
        raise ValueError('standard error not representable or zero')
    se = sqrt(total)
    estimate = _finite(ma - mb, 'mean difference')
    t_stat = _finite(estimate / se, 't statistic')
    denom = (via / total) ** 2 / (na - 1) + (vib / total) ** 2 / (nb - 1)
    if not (denom > 0) or not isfinite(denom):
        raise ValueError('Welch degrees of freedom undefined')
    df = _finite(1.0 / denom, 'degrees of freedom')
    p_value = _finite(_t_two_sided_p(t_stat, df), 'p value')
    crit = t_critical(1.0 - alpha, df)
    half = _finite(crit * se, 'confidence half-width')
    low, high = _finite(estimate - half, 'ci_low'), _finite(estimate + half, 'ci_high')
    return {
        'estimate': estimate, 'direction': 'a-b',
        'n_a': na, 'n_b': nb, 'missing_a': miss_a, 'missing_b': miss_b,
        'mean_a': ma, 'mean_b': mb, 'sd_a': sqrt(va), 'sd_b': sqrt(vb),
        'se': se, 'df': df, 't': t_stat,
        'p': p_value, 'p_underflow': p_value == 0.0,
        'p_method': 'normal_limit' if df > 1e14 else 'student_t',
        'alpha': alpha, 'confidence': 1.0 - alpha,
        'ci_low': low, 'ci_high': high,
        'method': 'Welch two-sample t, two-sided',
    }


def paired_t(first, second, alpha=0.05):
    """Aligned second-minus-first paired t inference with dz interval."""
    _valid_alpha(alpha)
    if type(first) not in (list, tuple) or type(second) not in (list, tuple):
        raise ValueError('paired inputs must be lists or tuples')
    if len(first) != len(second):
        raise ValueError('paired inputs must have equal length')
    differences, dropped = [], 0
    for i, (x, y) in enumerate(zip(first, second)):
        if x is not None:
            x = _number(x, f'first[{i}]')
        if y is not None:
            y = _number(y, f'second[{i}]')
        if x is None or y is None:
            dropped += 1
            continue
        differences.append(_finite(y - x, f'difference[{i}]'))
    n = len(differences)
    if n < 2:
        raise ValueError('at least two complete pairs required')
    mean, var = _mean_var(differences)
    sd = _finite(sqrt(var), 'difference standard deviation')
    if sd == 0:
        raise ValueError('zero difference variance; paired t inference undefined')
    se = sd / sqrt(n)
    df = n - 1
    t_stat = _finite(mean / se, 't statistic')
    p_value = _finite(_t_two_sided_p(t_stat, df), 'p value')
    crit = t_critical(1.0 - alpha, df)
    half = _finite(crit * se, 'confidence half-width')
    low, high = _finite(mean - half, 'ci_low'), _finite(mean + half, 'ci_high')
    dz = _finite(mean / sd, 'dz')
    if df > 1e14:
        zcrit = t_critical(1.0 - alpha, float('inf'))
        delta_low = _finite(t_stat - zcrit, 'delta_low')
        delta_high = _finite(t_stat + zcrit, 'delta_high')
        dz_method = 'normal limit of noncentral t'
    else:
        delta_low = _finite(_nct_root(t_stat, df, 1.0 - alpha / 2.0), 'delta_low')
        delta_high = _finite(_nct_root(t_stat, df, alpha / 2.0), 'delta_high')
        dz_method = 'noncentral t inversion (normal-theory paired differences)'
    root_n = sqrt(n)
    dz_low = _finite(delta_low / root_n, 'dz_ci_low')
    dz_high = _finite(delta_high / root_n, 'dz_ci_high')
    if not (dz_low <= dz <= dz_high):
        if not (dz_low - 1e-12 <= dz <= dz_high + 1e-12):
            raise ValueError('noncentral t interval failed to bracket dz')
    return {
        'estimate': mean, 'direction': 'second-first',
        'n_pairs': n, 'dropped': dropped, 'sd': sd, 'se': se,
        'df': df, 't': t_stat,
        'p': p_value, 'p_underflow': p_value == 0.0,
        'p_method': 'normal_limit' if df > 1e14 else 'student_t',
        'dz': dz, 'dz_ci_low': dz_low, 'dz_ci_high': dz_high,
        'dz_ci_confidence': 1.0 - alpha, 'dz_ci_method': dz_method,
        'alpha': alpha, 'confidence': 1.0 - alpha,
        'ci_low': low, 'ci_high': high,
        'method': 'paired t, two-sided',
    }


def _hedges_once(a, b):
    na, nb = len(a), len(b)
    ma, va = _mean_var(a)
    mb, vb = _mean_var(b)
    free = na + nb - 2
    pooled_var = _finite(
        ((na - 1) / free) * va + ((nb - 1) / free) * vb, 'pooled variance')
    if pooled_var <= 0:
        raise ValueError('zero pooled variance')
    correction = exp(lgamma(free / 2.0) - 0.5 * log(free / 2.0) -
                     lgamma((free - 1) / 2.0))
    value = _finite((ma - mb) / sqrt(pooled_var) * correction, 'Hedges g')
    return value, sqrt(pooled_var)


def hedges_g(a, b, B=10000, seed=42, alpha=0.05):
    """Standardized a-b effect with exact J correction and percentile bootstrap CI."""
    _valid_alpha(alpha)
    if type(B) is not int or B < 500:
        raise ValueError('B must be an integer >= 500')
    if type(seed) is not int:
        raise ValueError('seed must be an integer')
    first, miss_a = _clean_values(a, 'a')
    second, miss_b = _clean_values(b, 'b')
    if len(first) < 2 or len(second) < 2:
        raise ValueError('each group requires at least two observations')
    point, pooled_sd = _hedges_once(first, second)
    rng = random.Random(seed)
    na, nb = len(first), len(second)
    draws = []
    for _ in range(B):
        sa = [first[rng.randrange(na)] for _ in range(na)]
        sb = [second[rng.randrange(nb)] for _ in range(nb)]
        try:
            draws.append(_hedges_once(sa, sb)[0])
        except ValueError:
            pass
    failed = B - len(draws)
    if failed > B // 20:
        raise ValueError('more than 5% degenerate bootstrap resamples')
    draws.sort()
    return {
        'estimate': point, 'direction': 'a-b', 'pooled_sd': pooled_sd,
        'n_a': na, 'n_b': nb, 'missing_a': miss_a, 'missing_b': miss_b,
        'ci_low': _quantile_sorted(draws, alpha / 2.0),
        'ci_high': _quantile_sorted(draws, 1.0 - alpha / 2.0),
        'confidence': 1.0 - alpha, 'B': B, 'seed': seed,
        'failed': failed, 'method': 'exact-J Hedges g; percentile bootstrap',
    }


def adjust_p(pvals, method='holm'):
    """Return multiplicity-adjusted p values in input order."""
    if type(pvals) not in (list, tuple) or not pvals:
        raise ValueError('non-empty p-value sequence required')
    checked = []
    for i, p in enumerate(pvals):
        if type(p) is bool or type(p) not in (int, float) or not isfinite(p) or not (0 <= p <= 1):
            raise ValueError(f'pvals[{i}]: p value in [0, 1] required')
        checked.append(p)
    if method not in ('holm', 'bh'):
        raise ValueError('method must be holm or bh')
    m = len(checked)
    order = sorted(range(m), key=lambda i: checked[i])
    adjusted = [0.0] * m
    if method == 'holm':
        previous = 0.0
        for rank, index in enumerate(order):
            value = min(1.0, (m - rank) * checked[index])
            previous = max(previous, value)
            adjusted[index] = previous
    else:
        previous = 1.0
        for rank in range(m - 1, -1, -1):
            index = order[rank]
            value = min(1.0, checked[index] * m / (rank + 1))
            previous = min(previous, value)
            adjusted[index] = previous
    return adjusted


def outlier_flags(values):
    """Aligned Tukey flags; refuses n<4 or IQR zero."""
    if type(values) not in (list, tuple):
        raise ValueError('list or tuple required')
    flags = [None] * len(values)
    usable = []
    for i, x in enumerate(values):
        if x is None:
            continue
        usable.append((i, _number(x, f'values[{i}]')))
    if len(usable) < 4:
        raise ValueError('Tukey flags need at least four nonmissing values')
    ordered = sorted(x for _, x in usable)
    q1 = _quantile_sorted(ordered, 0.25)
    q3 = _quantile_sorted(ordered, 0.75)
    iqr = _finite(q3 - q1, 'IQR')
    if iqr <= 0:
        raise ValueError('zero IQR; use a documented domain rule instead')
    lower = _finite(q1 - 1.5 * iqr, 'lower fence')
    upper = _finite(q3 + 1.5 * iqr, 'upper fence')
    for i, x in usable:
        flags[i] = x < lower or x > upper
    return {
        'flags': flags, 'lower': lower, 'upper': upper,
        'n_used': len(usable), 'n_missing': len(values) - len(usable),
        'rule': 'Tukey 1.5*IQR with linear quantiles',
    }
