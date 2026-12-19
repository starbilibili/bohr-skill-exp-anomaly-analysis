"""Distribution tails, rank tests and effect estimates. All inference is deterministic."""

from math import exp, log, log1p, sqrt, lgamma, erfc, atanh, tanh, asin, pi, comb, fsum, isfinite
from statistics import median, NormalDist, StatisticsError
from itertools import combinations
from collections import Counter
import random

normal_ppf = NormalDist().inv_cdf


def mean(x):
    data = list(x)
    if not data:
        raise StatisticsError("mean requires at least one data point")
    return fsum(data) / len(data)


def variance(x):
    data = list(x)
    n = len(data)
    if n < 2:
        raise StatisticsError("variance requires at least two data points")
    m = fsum(data) / n
    return fsum((v - m) ** 2 for v in data) / (n - 1)


def stdev(x):
    return sqrt(variance(x))


def sf(z):
    return erfc(z / sqrt(2)) / 2


def nz(x):
    return x if abs(x) > 1e-290 else 1e-290


def beta_i(x, a, b):
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    if x > (a + 1) / (a + b + 2):
        return 1 - beta_i(1 - x, b, a)
    c = 1
    d = h = 1 / nz(1 - (a + b) * x / (a + 1))
    for i in range(1, 10001):
        k = a + 2 * i
        for v in (i * (b - i) * x / ((k - 1) * k), -(a + i) * (a + b + i) * x / (k * (k + 1))):
            d = 1 / nz(1 + v * d)
            c = nz(1 + v / c)
            h *= d * c
        if abs(d * c - 1) < 2e-15:
            break
    return h * exp(a * log(x) + b * log1p(-x) + lgamma(a + b) - lgamma(a) - lgamma(b)) / a


def gamma_q(a, x):
    if x <= 0:
        return 1.0
    factor = exp(a * log(x) - x - lgamma(a))
    if x < a + 1:
        t = s = 1 / a
        for i in range(1, 100001):
            t *= x / (a + i)
            s += t
            if t < s * 1e-15:
                break
        return max(0.0, 1 - factor * s)
    b = x + 1 - a
    c = 1e290
    d = h = 1 / b
    for i in range(1, 100001):
        v = i * (a - i)
        b += 2
        d = 1 / nz(v * d + b)
        c = nz(b + v / c)
        h *= d * c
        if abs(d * c - 1) < 1e-15:
            break
    return h * factor


def gamma_p(a, x):
    return 1 - gamma_q(a, x)


def chi2_sf(x, d):
    return gamma_q(d / 2, x / 2)


def f_sf(x, a, b):
    return beta_i(b / (b + a * x), b / 2, a / 2)


def t_sf(x, d):
    p = beta_i(d / (d + x * x), d / 2, 0.5) / 2
    return p if x >= 0 else 1 - p


def quantile(p, tail, *df):
    if not 0 < p < 1:
        raise ValueError("invalid probability")
    lo = 0
    hi = 1
    while tail(hi, *df) > 1 - p:
        hi *= 2
    for _ in range(64):
        x = (hi + lo) / 2
        if tail(x, *df) > 1 - p:
            lo = x
        else:
            hi = x
    return (hi + lo) / 2


def t_ppf(p, d):
    return quantile(p, t_sf, d) if p >= 0.5 else -quantile(1 - p, t_sf, d)


def f_ppf(p, a, b):
    return quantile(p, f_sf, a, b)


def chi2_ppf(p, d):
    return quantile(p, chi2_sf, d)


def pct(v, q):
    z = sorted(v)
    i = (len(z) - 1) * q
    k = int(i)
    return z[k] + (i - k) * (z[min(k + 1, len(z) - 1)] - z[k])


def ci(x, margin):
    return [x - margin, x + margin]


def describe(x):
    n = len(x)
    if not n:
        return {"n": 0}
    m = mean(x)
    s = sqrt(variance(x)) if n > 1 else None
    se = s / sqrt(n) if s != None else None
    a, b = pct(x, 0.25), pct(x, 0.75)
    u = s * sqrt((n - 1) / n) if s else 0
    return dict(
        n=n,
        mean=m,
        sd=s,
        se=se,
        mean_ci_95=ci(m, se * t_ppf(0.975, n - 1)) if n > 1 else None,
        median=median(x),
        q25=a,
        q75=b,
        iqr=b - a,
        min=min(x),
        max=max(x),
        skewness=mean([((v - m) / u) ** 3 for v in x]) if u else None,
        kurtosis=mean([((v - m) / u) ** 4 for v in x]) - 3 if u else None,
    )


def poly(x, *a):
    return sum(c * x**i for i, c in enumerate(a))


def shapiro(x):
    # Royston AS R94. Positive half weights, applied to ordered pair differences.
    n = len(x)
    if n < 3 or n > 5000 or max(x) == min(x):
        r = dict(skipped=True, n=n)
        if n > 5000 and max(x) > min(x):
            d = describe(x)
            jb = n * (d["skewness"] ** 2 + d["kurtosis"] ** 2 / 4) / 6
            r.update(jarque_bera=jb, p=chi2_sf(jb, 2))
        return r
    z = sorted(x)
    m = mean(x)
    if n == 3:
        a = [sqrt(0.5)]
    else:
        a = [-normal_ppf((i - 0.375) / (n + 0.25)) for i in range(1, n // 2 + 1)]
        norm = sqrt(2 * sum(v * v for v in a))
        a = [v / norm for v in a]
        r = 1 / sqrt(n)
        b = [a[0] + poly(r, 0, 0.221157, -0.147981, -2.07119, 4.434685, -2.706056)]
        if n > 5:
            b.append(a[1] + poly(r, 0, 0.042981, -0.293762, -1.752461, 5.682633, -3.582633))
        f = sqrt((0.5 - sum(v * v for v in b)) / (0.5 - sum(v * v for v in a[: len(b)])))
        a = b + [v * f for v in a[len(b) :]]
    w = min(
        1.0,
        fsum(v * (z[-1 - i] - z[i]) for i, v in enumerate(a)) ** 2
        / fsum((v - m) ** 2 for v in x),
    )
    y = log(max(1e-30, 1 - w))
    if n == 3:
        p = max(0.0, 6 / pi * (asin(sqrt(w)) - pi / 3))
    elif n <= 11:
        g = -2.273 + 0.459 * n
        p = (
            sf(
                (-log(g - y) - poly(n, 0.5440, -0.39978, 0.025054, -0.0006714))
                / exp(poly(n, 1.3822, -0.77857, 0.062767, -0.0020322))
            )
            if y < g
            else 0.0
        )
    else:
        l = log(n)
        p = sf(
            (y - poly(l, -1.5861, -0.31082, -0.083751, 0.0038915))
            / exp(poly(l, -0.4803, -0.082676, 0.0030302))
        )
    return dict(stat=w, p=min(1.0, p), n=n)


def ranks(x):
    c = Counter(x)
    d = {}
    s = 0
    for v, n in sorted(c.items()):
        d[v] = s + (n + 1) / 2
        s += n
    return [d[v] for v in x], sum(n**3 - n for n in c.values())


def adjust(ps, method):
    out = list(ps)
    m = len(ps)
    order = sorted(range(m), key=ps.__getitem__)
    if method == "fdr_bh":
        v = 1.0
        for i in range(m - 1, -1, -1):
            k = order[i]
            v = out[k] = min(v, ps[k] * m / (i + 1))
    elif method in ("holm", "holm_bonferroni"):
        v = 0
        for i, k in enumerate(order):
            v = out[k] = min(1.0, max(v, ps[k] * (m - i)))
    elif method == "bonferroni":
        out = [min(1.0, p * m) for p in ps]
    return out


def holm_bonferroni(p):
    return adjust(p, "holm")


def fdr_bh(p):
    return adjust(p, "fdr_bh")


def sided(lo, hi, alt):
    return min(1.0, 2 * min(lo, hi)) if alt == "two_sided" else hi if alt == "greater" else lo


def tail_t(v, d, alt):
    return sided(t_sf(-v, d), t_sf(v, d), alt)


def test(name, value, df, p, effect, estimate, interval, **extra):
    return dict(
        statistic=dict(name=name, value=value, df=df),
        p_raw=p,
        effect_size=dict(name=effect, value=estimate),
        ci=dict(ci_level=0.95, ci_low=interval[0], ci_high=interval[1], ci_target=effect),
        **extra
    )


def ttest(x, y=None, pooled=False, alt="two_sided"):
    if (
        len(x) < 2
        or (y is not None and len(y) < 2)
        or (len(set(x)) == 1 and (y is None or len(set(y)) == 1))
    ):
        return dict(skipped=True, p=None)
    n = len(x)
    v = variance(x)
    diff = mean(x)
    d = n - 1
    s = sqrt(v)
    se = s / sqrt(n)
    a = 1 / n
    if y is not None:
        m = len(y)
        u = variance(y)
        diff -= mean(y)
        d = n + m - 2
        a += 1 / m
        s = sqrt(((n - 1) * v + (m - 1) * u) / d)
        se = s * sqrt(a) if pooled else sqrt(v / n + u / m)
        if not pooled:
            d = se**4 / ((v / n) ** 2 / (n - 1) + (u / m) ** 2 / (m - 1))
    z = diff / se
    cohen = diff / s
    df = n - 1 if y is None else n + m - 2
    g = cohen * (1 - 3 / (4 * df - 1))
    return test(
        "t",
        z,
        d,
        tail_t(z, d, alt),
        "mean_diff",
        diff,
        ci(diff, se * t_ppf(0.975, d)),
        cohens_d=cohen,
        hedges_g=g,
        hedges_g_ci=ci(g, 1.959964 * sqrt(a + g * g / (2 * df))),
        mean_diff=diff,
    )


def boot(groups, fn, seed=1, paired=False, b=250):
    rng = random.Random(seed)
    total_n = sum(map(len, groups))
    cap = 200 if total_n > 800 and not paired else None
    if total_n > 300:
        b = max(15, min(b, 10000 // total_n))
    vals = []
    for _ in range(b):
        if paired:
            idx = rng.choices(range(len(groups[0])), k=len(groups[0]))
            sample = [[x[i] for i in idx] for x in groups]
        else:
            sample = [rng.choices(x, k=min(len(x), cap) if cap else len(x)) for x in groups]
        try:
            vals.append(fn(sample))
        except (ZeroDivisionError, ValueError):
            pass
    return [pct(vals, 0.025), pct(vals, 0.975)] if vals else [None, None]


def uvalue(x, y):
    r, t = ranks(x + y)
    return sum(r[: len(x)]) - len(x) * (len(x) + 1) / 2, t


def wilvalue(x):
    v = [a for a in x if a]
    r, t = ranks(list(map(abs, v)))
    return sum(b for a, b in zip(v, r) if a > 0), t, len(v)


def ranktest(x, y=None, seed=1, alt="two_sided"):
    if len(set(list(x) + list(y or []))) <= 1:
        return dict(skipped=True, p=None)
    signed = y is None
    n = len(x)
    if signed:
        u, t, n = wilvalue(x)
        total = n * (n + 1) / 2
        var = n * (n + 1) * (2 * n + 1) / 24 - t / 48
        exact = n <= 40 and not t
        if exact:
            counts = Counter({0: 1})
            for i in range(1, n + 1):
                counts += Counter({s + i: c for s, c in counts.items()})
    else:
        m = len(y)
        N = n + m
        u, t = uvalue(x, y)
        total = n * m
        var = total * (N + 1 - t / N / (N - 1)) / 12
        exact = max(n, m) <= 12 and not t
        if exact:
            dp = [Counter() for _ in range(n + 1)]
            dp[0][0] = 1
            for i in range(1, N + 1):
                for j in range(min(i, n), 0, -1):
                    dp[j].update({k + i - j: v for k, v in dp[j - 1].items()})
            counts = dp[n]
    if exact:
        size = sum(counts.values())
        p = sided(
            sum(c for k, c in counts.items() if k <= u) / size,
            sum(c for k, c in counts.items() if k >= u) / size,
            alt,
        )
    else:
        delta = u - total / 2
        cc = 0 if signed else 0.5
        p = (
            sided(sf((-delta - cc) / sqrt(var)), sf((delta - cc) / sqrt(var)), alt)
            if var
            else 1.0
        )

    def rb(g):
        if signed:
            w, _, k = wilvalue(g[0])
            return 4 * w / k / (k + 1) - 1
        return 2 * uvalue(*g)[0] / total - 1

    groups = [x] if signed else [x, y]

    def hl(g):
        if signed:
            return median([(a + b) / 2 for i, a in enumerate(g[0]) for b in g[0][i:]])
        return median([a - b for a in g[0] for b in g[1]])

    if total > 2000:

        def hl(g):
            rng = random.Random(seed)
            return median(
                [
                    (a + b) / 2 if signed else a - b
                    for a, b in zip(rng.choices(g[0], k=400), rng.choices(g[-1], k=400))
                ]
            )

    r = rb(groups) if total else 0
    return test(
        "W" if signed else "U",
        min(u, total - u) if signed and alt == "two_sided" else u,
        None,
        p,
        "rank_biserial_r",
        r,
        boot(groups, rb, seed),
        exact=exact,
        rank_biserial_r=r,
        cliffs_delta=None if signed else r,
        hodges_lehmann_median_diff=hl(groups),
        hl_ci=boot(groups, hl, seed, b=150),
        hl_sampled=total > 2000,
    )


def components(g):
    n = sum(map(len, g))
    m = fsum(map(sum, g)) / n
    between = sum(len(x) * (mean(x) - m) ** 2 for x in g)
    within = sum((len(x) - 1) * variance(x) for x in g)
    return between, within, n


def levene(g):
    a, b, n = components([[abs(y - m) for y in x] for x in g for m in [median(x)]])
    if b == 0:
        return dict(stat=None, p=None, skipped=True)
    k = len(g)
    f = a * (n - k) / b / (k - 1)
    return dict(stat=f, p=f_sf(f, k - 1, n - k))


def kruskal(g, seed=1, repeated=False):
    k = len(g)
    n = len(g[0]) if repeated else sum(map(len, g))

    def stat(xs):
        if repeated:
            rows = [ranks(list(row)) for row in zip(*xs)]
            ties = sum(t for r, t in rows)
            if ties == n * (k**3 - k):
                return 0.0
            return (
                12 * sum(sum(c) ** 2 for c in zip(*(r for r, t in rows))) / n / k / (k + 1)
                - 3 * n * (k + 1)
            ) / (1 - ties / n / (k**3 - k))
        r, t = ranks(sum(xs, []))
        if t == n**3 - n:
            return 0.0
        s = i = 0
        for x in xs:
            s += sum(r[i : i + len(x)]) ** 2 / len(x)
            i += len(x)
        return max(0, (12 * s / n / (n + 1) - 3 * (n + 1)) / (1 - t / (n**3 - n)))

    def effect(xs):
        if not repeated and (n == k or all(v == xs[0][0] for group in xs for v in group)):
            return 0.0
        return stat(xs) / n / (k - 1) if repeated else (stat(xs) - k + 1) / (n - k)

    h = stat(g)
    name = "kendall_w" if repeated else "epsilon_squared"
    return test(
        "chi2" if repeated else "H",
        h,
        k - 1,
        chi2_sf(h, k - 1),
        name,
        effect(g),
        boot(g, effect, seed, repeated),
        **{name: effect(g)}
    )


import math
from decimal import Decimal as D, getcontext, localcontext

getcontext().prec = 28


def check(ok, msg):
    if not ok:
        raise ValueError(msg)


def dec(v):
    x = D(str(v))
    check(x.is_finite(), "nonfinite")
    return x


def fmt(v):
    return format(v.normalize(), "f") if v else "0"


def convert(v, u, t, cfg, delta=False):
    family = next((m for m in cfg["units"].values() if u in m and t in m), None)
    check(family, "dimension mismatch " + str((u, t)))
    offsets = {} if delta else cfg["offset"]
    return (dec(v) * dec(family[u]) + dec(offsets.get(u) or 0) - dec(offsets.get(t) or 0)) / dec(
        family[t]
    )


def gauss(a, b):
    m = [list(x) + [v] for x, v in zip(a, b)]
    for i in range(len(m)):
        j = max(range(i, len(m)), key=lambda j: abs(m[j][i]))
        m[i], m[j] = m[j], m[i]
        q = m[i][i]
        check(abs(q) > 1e-14, "singular")
        m[i] = [x / q for x in m[i]]
        for j, r in enumerate(m):
            if j != i:
                f = r[i]
                m[j] = [x - f * y for x, y in zip(r, m[i])]
    return [r[-1] for r in m]


def dot(a, b):
    return sum(x * y for x, y in zip(a, b))


from functools import lru_cache

critical = lru_cache(None)(lambda df: t_ppf(0.975, df))


def fit(x, y):
    n = len(y)
    a = mean(x)
    b = mean(y)
    ss = sum((v - a) ** 2 for v in x)
    slope = sum((v - a) * (w - b) for v, w in zip(x, y)) / ss if ss else 0
    intercept = b - a * slope
    rss = sum((w - intercept - v * slope) ** 2 for v, w in zip(x, y))
    total = sum((w - b) ** 2 for w in y)
    margin = critical(n - 2) * sqrt(rss / (n - 2) / ss) if n > 2 and ss else None
    return dict(
        slope=slope,
        intercept=intercept,
        rmse=sqrt(rss / n),
        r2=max(0, 1 - rss / total) if total else None,
        ci95=[slope - margin, slope + margin] if margin != None else None,
    )


def trend(x, y, cfg):
    n = len(y)
    r = fit(x, y)
    r.update(
        n=n,
        start=y[0],
        end=y[-1],
        peak=max(y),
        inflection_points=[],
        plateau_intervals=[],
        points=list(map(list, zip(x, y))),
    )
    if n < 2:
        r.update(slope=None, insufficient=True)
        return r
    idx = sorted({round(i * (n - 1) / min(119, n - 1)) for i in range(min(120, n))})
    r["theil_sen"] = median((y[j] - y[i]) / (x[j] - x[i]) for i, j in combinations(idx, 2))
    r["spearman"] = (
        fit(ranks(x)[0], ranks(y)[0])["slope"]
        / sqrt(variance(ranks(y)[0]) / variance(ranks(x)[0]))
        if len(set(y)) > 1
        else None
    )
    d = [(y[i + 1] - y[i]) / (x[i + 1] - x[i]) for i in range(n - 1)]
    r["first_peak"] = x[max(range(n - 1), key=lambda i: abs(d[i])) + 1]
    r["turns"] = [x[i] for i in range(1, n - 1) if d[i - 1] * d[i] < 0]
    if n > 2:
        r["curvature_peak"] = x[
            max(range(1, n - 1), key=lambda i: abs(d[i] - d[i - 1]) / (x[i + 1] - x[i - 1]))
        ]
    # Normalized hinge with prefix moments of the right-hand tail.
    span = x[-1] - x[0]
    u = [(v - x[0]) / span for v in x]
    sx = sum(u)
    sxx = dot(u, u)
    sy = sum(y)
    sxy = dot(u, y)
    syy = dot(y, y)
    best = 0
    tx = txx = ty = txy = 0
    for i in range(n - 1, 1, -1):
        z = u[i]
        m = n - i
        tx += z
        txx += z * z
        ty += y[i]
        txy += z * y[i]
        if m < 3 or not r["rmse"]:
            continue
        h = tx - z * m
        xh = txx - z * tx
        hh = xh - z * h
        yh = txy - z * ty
        try:
            b = gauss([[n, sx, h], [sx, sxx, xh], [h, xh, hh]], [sy, sxy, yh])
        except ValueError:
            continue
        rss = max(syy - dot(b, [sy, sxy, yh]), 1e-14 * syy, 1e-300)
        gain = n * log(max(1e-300, n * r["rmse"] ** 2 / rss)) - 2 * log(n)
        if gain > max(best, cfg["bic"]):
            best = gain
            r["inflection_points"] = [
                dict(
                    x=x[i],
                    delta_slope=b[2] / span,
                    bic_gain=gain,
                    left=b[1] / span,
                    right=(b[1] + b[2]) / span,
                )
            ]
    k = cfg["plateau_n"]
    scale = max(max(y) - min(y), 1e-12)
    spans = []
    for i in range(n - k + 1):
        v = y[i : i + k]
        mu = mean(v)
        cv = (
            stdev(v) / abs(mu)
            if abs(mu) > 1e-10 * scale
            else median(abs(t - median(v)) for t in v) / scale
        )
        if (
            cv <= cfg["cv"]
            and abs(fit(x[i : i + k], v)["slope"]) <= cfg["slope"]
            and abs(v[-1] - v[0]) <= cfg["drift"] * max(abs(mu), scale)
        ):
            if spans and i <= spans[-1][1]:
                spans[-1][1] = i + k - 1
            else:
                spans.append([i, i + k - 1])
    for i, j in spans:
        v = y[i : j + 1]
        r["plateau_intervals"].append(
            dict(
                window=[x[i], x[j]],
                mean=mean(v),
                median=median(v),
                cv_percent=100 * stdev(v) / abs(mean(v)) if mean(v) else None,
                drift=v[-1] - v[0],
            )
        )
    return r


def spread(vals):
    if not vals:
        return dict(n=0)
    mu = median(vals)
    a, b = pct(vals, 0.25), pct(vals, 0.75)
    return dict(
        n=len(vals),
        median=mu,
        mean=mean(vals),
        sd=stdev(vals) if len(vals) > 1 else 0,
        mad=median(abs(x - mu) for x in vals),
        q1=a,
        q3=b,
        minimum=min(vals),
        maximum=max(vals),
    )


def variance_parts(groups):
    k = len(groups)
    n = sum(map(len, groups))
    if k < 2 or n <= k:
        return dict(levels=k, icc=None)
    mu = mean(v for g in groups for v in g)
    between = sum(len(g) * (mean(g) - mu) ** 2 for g in groups) / (k - 1)
    within = sum(sum((v - u) ** 2 for v in g) for g in groups for u in [mean(g)]) / (n - k)
    size = (n - sum(len(g) ** 2 for g in groups) / n) / (k - 1)
    denom = between + (size - 1) * within
    out = dict(
        levels=k,
        icc=(between - within) / denom if denom else None,
        ms_between=between,
        ms_within=within,
    )
    f_stat = between / within if within else None
    out["f_stat"] = f_stat
    out["df_between"] = k - 1
    out["df_within"] = n - k
    out["p_value"] = f_sf(f_stat, k - 1, n - k) if f_stat is not None else None
    if all(len(g) >= 2 for g in groups):
        out["levene"] = levene(groups)
    if out["p_value"] is not None and out["p_value"] < 0.05 and 2 <= k <= 12:
        try:
            out["kruskal_p"] = kruskal(groups)["p_raw"]
        except (ValueError, ZeroDivisionError):
            pass
    return out


def median_dec(dvals):
    zs = sorted(dvals)
    n = len(zs)
    mid = n // 2
    if n % 2:
        return zs[mid]
    with localcontext() as ctx:
        ctx.prec = max(getcontext().prec, 36)
        return (zs[mid - 1] + zs[mid]) / 2


def pct_dec(dvals, q):
    zs = sorted(dvals)
    i = (len(zs) - 1) * q
    k = int(i)
    frac = D(str(i - k))
    with localcontext() as ctx:
        ctx.prec = max(getcontext().prec, 36)
        return zs[k] + frac * (zs[min(k + 1, len(zs) - 1)] - zs[k])


def spread_dec(dvals):
    if not dvals:
        return dict(n=0)
    with localcontext() as ctx:
        ctx.prec = max(getcontext().prec, 36)
        med = median_dec(dvals)
        q1 = pct_dec(dvals, 0.25)
        q3 = pct_dec(dvals, 0.75)
        mad = median_dec([abs(x - med) for x in dvals])
        mu = sum(dvals) / D(len(dvals))
        sd = (
            (sum((x - mu) ** 2 for x in dvals) / D(len(dvals) - 1)).sqrt()
            if len(dvals) > 1
            else D(0)
        )
    return dict(
        n=len(dvals),
        median_dec=med,
        q1_dec=q1,
        q3_dec=q3,
        mad_dec=mad,
        median=float(med),
        mean=float(mu),
        sd=float(sd),
        mad=float(mad),
        q1=float(q1),
        q3=float(q3),
        minimum=float(min(dvals)),
        maximum=float(max(dvals)),
    )


def trend_dec(x, y_dec, cfg):
    y0 = min(y_dec)
    with localcontext() as ctx:
        ctx.prec = max(getcontext().prec, 36)
        shifted = [float(v - y0) for v in y_dec]
        start_dec = y_dec[0]
        end_dec = y_dec[-1]
        peak_dec = max(y_dec)
        r = trend(x, shifted, cfg)
        r["start"] = float(start_dec)
        r["end"] = float(end_dec)
        r["peak"] = float(peak_dec)
        r["net_change"] = float(end_dec - start_dec)
        if r.get("intercept") is not None:
            r["intercept"] = float(y0 + D(str(r["intercept"])))
        for interval in r.get("plateau_intervals", []):
            interval["_mean_shifted"] = interval["mean"]
            interval["_median_shifted"] = interval["median"]
            interval["mean"] = float(y0 + D(str(interval["mean"])))
            interval["median"] = float(y0 + D(str(interval["median"])))
        r["points"] = [[xx, float(y0 + D(str(yy)))] for xx, yy in r["points"]]
    return r


def detect_modes(vals, min_n=4):
    xs = sorted(vals)
    n = len(xs)
    if n < 2 * min_n:
        return None
    gaps = [xs[i + 1] - xs[i] for i in range(n - 1)]
    pos = [g for g in gaps if g > 0]
    if not pos:
        return None
    step = median(pos)
    cut = 3 * step + 1e-12
    clusters = []
    cur = [xs[0]]
    for i in range(n - 1):
        if gaps[i] > cut:
            clusters.append(cur)
            cur = [xs[i + 1]]
        else:
            cur.append(xs[i + 1])
    clusters.append(cur)
    dense = [c for c in clusters if len(c) >= min_n]
    if len(dense) < 2:
        return None
    for a, b in zip(dense, dense[1:]):
        gap = b[0] - a[-1]
        iqr1 = pct(a, 0.75) - pct(a, 0.25)
        iqr2 = pct(b, 0.75) - pct(b, 0.25)
        mad1 = median([abs(v - median(a)) for v in a])
        mad2 = median([abs(v - median(b)) for v in b])
        if gap <= max(4 * (iqr1 + iqr2 + 1e-12), 5 * (mad1 + mad2 + 1e-12)):
            return None
        v1 = variance(a) if len(a) > 1 else 0.0
        v2 = variance(b) if len(b) > 1 else 0.0
        ashman = abs(mean(a) - mean(b)) / sqrt((v1 + v2) / 2 + 1e-24)
        if ashman < 3.0:
            return None
    return dense
