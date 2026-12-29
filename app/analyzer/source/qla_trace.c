/* Fast line-of-sight tests against Quake 3 / Quake Live map geometry (opaque world brushes + curved patches).
   Mirrors qla_bsp.py exactly; Python passes in the already-parsed arrays and keeps them alive. */
#include <math.h>
#include <stdlib.h>
#include <string.h>

#if defined(_WIN32)
#define API __declspec(dllexport)
#else
#define API
#endif

typedef struct {
	const int *nodes;        /* [n][3]: plane, child0, child1 */
	const double *planes;    /* [p][4]: nx, ny, nz, dist */
	const int *leaf_fb, *leaf_nb, *leafbrushes;
	const unsigned char *occluder;
	const int *side_start, *side_count, *side_plane; /* per brush: range into side_plane */
	int *checked;
	int stamp;
	/* patches */
	int ntri, ngroup;
	const double *t0, *e1, *e2, *tmin, *tmax;     /* [ntri][3] */
	const double *g_lo, *g_hi;                    /* [ngroup][3] */
	const int *g_start, *g_end;
} Ctx;

#define EPS 0.125

static int leaf_hit(Ctx *c, int leaf, const double *a, const double *b) {
	int fb = c->leaf_fb[leaf], nb = c->leaf_nb[leaf];
	for (int k = fb; k < fb + nb; ++k) {
		int br = c->leafbrushes[k];
		if (!c->occluder[br] || c->checked[br] == c->stamp) continue;
		c->checked[br] = c->stamp;
		int s0 = c->side_start[br], ns = c->side_count[br];
		double enter = -1.0, leave = 1.0;
		int ok = 1, miss = 0;
		for (int s = s0; s < s0 + ns; ++s) {
			const double *pl = c->planes + 4 * c->side_plane[s];
			double d1 = pl[0] * a[0] + pl[1] * a[1] + pl[2] * a[2] - pl[3];
			double d2 = pl[0] * b[0] + pl[1] * b[1] + pl[2] * b[2] - pl[3];
			if (d1 > 0 && d2 > 0) { miss = 1; break; }
		}
		if (miss) continue;
		for (int s = s0; s < s0 + ns; ++s) {
			const double *pl = c->planes + 4 * c->side_plane[s];
			double x1 = pl[0] * a[0] + pl[1] * a[1] + pl[2] * a[2] - pl[3];
			double x2 = pl[0] * b[0] + pl[1] * b[1] + pl[2] * b[2] - pl[3];
			if (x1 <= 0 && x2 <= 0) continue;
			if (x1 > x2) { double f = (x1 - EPS) / (x1 - x2); if (f > enter) enter = f; }
			else { double f = (x1 + EPS) / (x1 - x2); if (f < leave) leave = f; }
			if (enter >= leave) { ok = 0; break; }
		}
		if (ok && enter < leave) {
			double e = enter > 0 ? enter : 0;
			if (e >= 0 && e <= 1) return 1;
		}
	}
	return 0;
}

static int node_hit(Ctx *c, int num, double f1, double f2, const double *a, const double *b) {
	while (num >= 0) {
		const int *nd = c->nodes + 3 * num;
		const double *pl = c->planes + 4 * nd[0];
		double p1[3], p2[3];
		for (int k = 0; k < 3; ++k) { p1[k] = a[k] + (b[k] - a[k]) * f1; p2[k] = a[k] + (b[k] - a[k]) * f2; }
		double t1 = pl[0] * p1[0] + pl[1] * p1[1] + pl[2] * p1[2] - pl[3];
		double t2 = pl[0] * p2[0] + pl[1] * p2[1] + pl[2] * p2[2] - pl[3];
		if (t1 >= 0 && t2 >= 0) { num = nd[1]; continue; }
		if (t1 < 0 && t2 < 0) { num = nd[2]; continue; }
		double frac = t1 / (t1 - t2);
		double fm = f1 + (f2 - f1) * frac;
		int near_ = t1 >= 0 ? nd[1] : nd[2], far_ = t1 >= 0 ? nd[2] : nd[1];
		if (node_hit(c, near_, f1, fm, a, b)) return 1;
		return node_hit(c, far_, fm, f2, a, b);
	}
	return leaf_hit(c, -1 - num, a, b);
}

static int patch_hit(Ctx *c, const double *a, const double *b) {
	if (c->ntri <= 0) return 0;
	double d[3], lo[3], hi[3], inv[3];
	for (int k = 0; k < 3; ++k) {
		d[k] = b[k] - a[k];
		lo[k] = a[k] < b[k] ? a[k] : b[k];
		hi[k] = a[k] < b[k] ? b[k] : a[k];
		inv[k] = 1.0 / (fabs(d[k]) < 1e-9 ? 1e-9 : d[k]);
	}
	for (int g = 0; g < c->ngroup; ++g) {
		double tn = -1e300, tf = 1e300;
		for (int k = 0; k < 3; ++k) {
			double t1 = (c->g_lo[3 * g + k] - a[k]) * inv[k], t2 = (c->g_hi[3 * g + k] - a[k]) * inv[k];
			double mn = t1 < t2 ? t1 : t2, mx = t1 < t2 ? t2 : t1;
			if (mn > tn) tn = mn;
			if (mx < tf) tf = mx;
		}
		if (!(tn <= tf && tf >= 0 && tn <= 1)) continue;
		for (int i = c->g_start[g]; i < c->g_end[g]; ++i) {
			const double *mi = c->tmin + 3 * i, *ma = c->tmax + 3 * i;
			if (ma[0] < lo[0] || ma[1] < lo[1] || ma[2] < lo[2] || mi[0] > hi[0] || mi[1] > hi[1] || mi[2] > hi[2]) continue;
			const double *e1 = c->e1 + 3 * i, *e2 = c->e2 + 3 * i, *t0 = c->t0 + 3 * i;
			double pv[3] = {d[1] * e2[2] - d[2] * e2[1], d[2] * e2[0] - d[0] * e2[2], d[0] * e2[1] - d[1] * e2[0]};
			double det = e1[0] * pv[0] + e1[1] * pv[1] + e1[2] * pv[2];
			if (fabs(det) <= 1e-9) continue;
			double iv = 1.0 / det;
			double tv[3] = {a[0] - t0[0], a[1] - t0[1], a[2] - t0[2]};
			double u = (tv[0] * pv[0] + tv[1] * pv[1] + tv[2] * pv[2]) * iv;
			if (u < 0 || u > 1) continue;
			double qv[3] = {tv[1] * e1[2] - tv[2] * e1[1], tv[2] * e1[0] - tv[0] * e1[2], tv[0] * e1[1] - tv[1] * e1[0]};
			double v = (qv[0] * d[0] + qv[1] * d[1] + qv[2] * d[2]) * iv;
			if (v < 0 || u + v > 1) continue;
			double t = (e2[0] * qv[0] + e2[1] * qv[1] + e2[2] * qv[2]) * iv;
			if (t > 0.002 && t < 0.998) return 1;
		}
	}
	return 0;
}

API Ctx *qla_ctx_new(const int *nodes, const double *planes, const int *leaf_fb, const int *leaf_nb,
                     const int *leafbrushes, const unsigned char *occluder, int nbrush, const int *side_start,
                     const int *side_count, const int *side_plane, int ntri, const double *t0, const double *e1,
                     const double *e2, const double *tmin, const double *tmax, int ngroup, const double *g_lo,
                     const double *g_hi, const int *g_start, const int *g_end) {
	Ctx *c = (Ctx *)calloc(1, sizeof(Ctx));
	c->nodes = nodes; c->planes = planes; c->leaf_fb = leaf_fb; c->leaf_nb = leaf_nb; c->leafbrushes = leafbrushes;
	c->occluder = occluder; c->side_start = side_start; c->side_count = side_count; c->side_plane = side_plane;
	c->checked = (int *)calloc(nbrush > 0 ? nbrush : 1, sizeof(int));
	c->ntri = ntri; c->t0 = t0; c->e1 = e1; c->e2 = e2; c->tmin = tmin; c->tmax = tmax;
	c->ngroup = ngroup; c->g_lo = g_lo; c->g_hi = g_hi; c->g_start = g_start; c->g_end = g_end;
	return c;
}

API void qla_ctx_free(Ctx *c) { if (c) { free(c->checked); free(c); } }

API int qla_blocked(Ctx *c, const double *a, const double *b) {
	c->stamp++;
	if (node_hit(c, 0, 0.0, 1.0, a, b)) return 1;
	return patch_hit(c, a, b);
}

/* visible if any of npts points is unblocked from eye */
API int qla_visible(Ctx *c, const double *eye, const double *pts, int npts) {
	for (int i = 0; i < npts; ++i)
		if (!qla_blocked(c, eye, pts + 3 * i)) return 1;
	return 0;
}
