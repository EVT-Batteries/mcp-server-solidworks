using System;

namespace SolidworksExecution.Services
{
    // Voxel grid and triangle rasteriser of occupancy_grid. COM-free on purpose: it compiles on its
    // own (csc VoxelRaster.cs + a test file), so the rasteriser can be checked offline.
    //
    // Every triangle is rasterised completely: for each voxel column of its bounding box along the
    // two minor axes of its normal, the voxels its plane crosses are tested with an exact
    // triangle / cube separating-axis test, so a large triangle (a flat sheet tessellated as two
    // triangles per face) marks every voxel it touches. Misses counts triangles that overlap the
    // grid box but marked no voxel: a self-check that must stay 0.
    internal sealed class VoxelGrid
    {
        public double Ox, Oy, Oz, R;
        public int Nx, Ny, Nz;
        public int[] Owner;     // last component id that marked the voxel, 0 = free
        public long Triangles;  // triangles that reached the grid
        public long Misses;     // triangles overlapping the grid box that touched no voxel (bug if > 0)

        // Marks the voxels the component's triangles overlap (t: 9 floats per triangle, component
        // coordinates); returns how many distinct voxels this call marked for `id`.
        // m: component -> frame affine (12 numbers, rotation row major + translation, row vectors).
        public int Mark(float[] t, double[] m, int id)
        {
            int count = 0;
            var u = new double[3][];
            for (int q = 0; q < 3; q++) u[q] = new double[3];
            double inv = 1.0 / R;
            for (int i = 0; i + 8 < t.Length; i += 9)
            {
                for (int q = 0; q < 3; q++)
                {
                    double x = t[i + 3 * q], y = t[i + 3 * q + 1], z = t[i + 3 * q + 2];
                    u[q][0] = (x * m[0] + y * m[3] + z * m[6] + m[9] - Ox) * inv;
                    u[q][1] = (x * m[1] + y * m[4] + z * m[7] + m[10] - Oy) * inv;
                    u[q][2] = (x * m[2] + y * m[5] + z * m[8] + m[11] - Oz) * inv;
                }
                count += Triangle(u[0], u[1], u[2], id);
            }
            return count;
        }

        private int N(int axis) { return axis == 0 ? Nx : axis == 1 ? Ny : Nz; }

        private int Set(int ix, int iy, int iz, int id)
        {
            int idx = ix + Nx * (iy + Ny * iz);
            if (Owner[idx] == id) return 0;
            Owner[idx] = id;
            return 1;
        }

        // One triangle in grid units (voxel (i,j,k) = the unit cube [i,i+1]x[j,j+1]x[k,k+1]);
        // returns the voxels newly marked for `id`.
        public int Triangle(double[] a, double[] b, double[] c, int id)
        {
            var lo = new int[3];
            var hi = new int[3];
            for (int ax = 0; ax < 3; ax++)
            {
                double mn = Math.Min(a[ax], Math.Min(b[ax], c[ax]));
                double mx = Math.Max(a[ax], Math.Max(b[ax], c[ax]));
                if (double.IsNaN(mn) || double.IsNaN(mx) || mx < 0 || mn > N(ax)) return 0;
                lo[ax] = (int)Math.Max(0, Math.Floor(mn));
                hi[ax] = (int)Math.Min(N(ax) - 1, Math.Floor(mx));
                if (lo[ax] > hi[ax]) return 0;
            }
            Triangles++;
            double e1x = b[0] - a[0], e1y = b[1] - a[1], e1z = b[2] - a[2];
            double e2x = c[0] - a[0], e2y = c[1] - a[1], e2z = c[2] - a[2];
            var n = new[] { e1y * e2z - e1z * e2y, e1z * e2x - e1x * e2z, e1x * e2y - e1y * e2x };
            double nlen = Math.Sqrt(n[0] * n[0] + n[1] * n[1] + n[2] * n[2]);
            int count = 0;
            if (nlen < 1e-12)
            {
                // Degenerate (a sliver or a point): sample its edges.
                count += Segment(a, b, id);
                count += Segment(b, c, id);
                count += Segment(c, a, id);
                return count;
            }
            int d = 0;
            if (Math.Abs(n[1]) > Math.Abs(n[d])) d = 1;
            if (Math.Abs(n[2]) > Math.Abs(n[d])) d = 2;
            int p = (d + 1) % 3, q = (d + 2) % 3;
            double nd = n[d], np = n[p], nq = n[q];
            double w = n[0] * a[0] + n[1] * a[1] + n[2] * a[2];
            var cell = new int[3];
            long touched = 0;
            for (int ip = lo[p]; ip <= hi[p]; ip++)
                for (int iq = lo[q]; iq <= hi[q]; iq++)
                {
                    // The plane's extent along d over this column (a superset of the triangle's).
                    double t00 = (w - np * ip - nq * iq) / nd;
                    double t10 = (w - np * (ip + 1) - nq * iq) / nd;
                    double t01 = (w - np * ip - nq * (iq + 1)) / nd;
                    double t11 = (w - np * (ip + 1) - nq * (iq + 1)) / nd;
                    double tmin = Math.Min(Math.Min(t00, t10), Math.Min(t01, t11));
                    double tmax = Math.Max(Math.Max(t00, t10), Math.Max(t01, t11));
                    int k0 = (int)Math.Max(lo[d], Math.Floor(tmin));
                    int k1 = (int)Math.Min(hi[d], Math.Floor(tmax));
                    for (int k = k0; k <= k1; k++)
                    {
                        cell[d] = k; cell[p] = ip; cell[q] = iq;
                        if (TriBoxOverlap(cell[0] + 0.5, cell[1] + 0.5, cell[2] + 0.5, 0.5 + 1e-6, 0.5 + 1e-6, 0.5 + 1e-6, a, b, c))
                        {
                            touched++;
                            count += Set(cell[0], cell[1], cell[2], id);
                        }
                    }
                }
            if (touched == 0
                && TriBoxOverlap(Nx / 2.0, Ny / 2.0, Nz / 2.0, Nx / 2.0 - 1e-6, Ny / 2.0 - 1e-6, Nz / 2.0 - 1e-6, a, b, c))
                Misses++;
            return count;
        }

        private int Segment(double[] a, double[] b, int id)
        {
            double len = Math.Sqrt((b[0] - a[0]) * (b[0] - a[0]) + (b[1] - a[1]) * (b[1] - a[1]) + (b[2] - a[2]) * (b[2] - a[2]));
            int steps = Math.Max(1, (int)Math.Min(1e7, Math.Ceiling(len / 0.25)));
            int count = 0;
            for (int s = 0; s <= steps; s++)
            {
                double f = (double)s / steps;
                double fx = Math.Floor(a[0] + f * (b[0] - a[0]));
                double fy = Math.Floor(a[1] + f * (b[1] - a[1]));
                double fz = Math.Floor(a[2] + f * (b[2] - a[2]));
                if (fx < 0 || fy < 0 || fz < 0 || fx >= Nx || fy >= Ny || fz >= Nz) continue;
                count += Set((int)fx, (int)fy, (int)fz, id);
            }
            return count;
        }

        // Separating-axis triangle / axis-aligned box test (Akenine-Moller): the 3 box axes, the
        // triangle normal and the 9 edge x axis cross products. (cx, cy, cz) the box centre,
        // hx, hy, hz its half extents.
        public static bool TriBoxOverlap(double cx, double cy, double cz, double hx, double hy, double hz,
            double[] A, double[] B, double[] C)
        {
            double ax = A[0] - cx, ay = A[1] - cy, az = A[2] - cz;
            double bx = B[0] - cx, by = B[1] - cy, bz = B[2] - cz;
            double qx = C[0] - cx, qy = C[1] - cy, qz = C[2] - cz;
            if (Math.Min(ax, Math.Min(bx, qx)) > hx || Math.Max(ax, Math.Max(bx, qx)) < -hx) return false;
            if (Math.Min(ay, Math.Min(by, qy)) > hy || Math.Max(ay, Math.Max(by, qy)) < -hy) return false;
            if (Math.Min(az, Math.Min(bz, qz)) > hz || Math.Max(az, Math.Max(bz, qz)) < -hz) return false;
            double[] ex = { bx - ax, qx - bx, ax - qx };
            double[] ey = { by - ay, qy - by, ay - qy };
            double[] ez = { bz - az, qz - bz, az - qz };
            for (int e = 0; e < 3; e++)
            {
                // axis = X x edge = (0, -ez, ey)
                if (!AxisOverlap(0, -ez[e], ey[e], hx, hy, hz, ax, ay, az, bx, by, bz, qx, qy, qz)) return false;
                // axis = Y x edge = (ez, 0, -ex)
                if (!AxisOverlap(ez[e], 0, -ex[e], hx, hy, hz, ax, ay, az, bx, by, bz, qx, qy, qz)) return false;
                // axis = Z x edge = (-ey, ex, 0)
                if (!AxisOverlap(-ey[e], ex[e], 0, hx, hy, hz, ax, ay, az, bx, by, bz, qx, qy, qz)) return false;
            }
            double nx = ey[0] * ez[1] - ez[0] * ey[1];
            double ny = ez[0] * ex[1] - ex[0] * ez[1];
            double nz = ex[0] * ey[1] - ey[0] * ex[1];
            return AxisOverlap(nx, ny, nz, hx, hy, hz, ax, ay, az, bx, by, bz, qx, qy, qz);
        }

        private static bool AxisOverlap(double x, double y, double z, double hx, double hy, double hz,
            double ax, double ay, double az, double bx, double by, double bz, double qx, double qy, double qz)
        {
            if (x == 0 && y == 0 && z == 0) return true;
            double p0 = x * ax + y * ay + z * az;
            double p1 = x * bx + y * by + z * bz;
            double p2 = x * qx + y * qy + z * qz;
            double r = hx * Math.Abs(x) + hy * Math.Abs(y) + hz * Math.Abs(z);
            return !(Math.Min(p0, Math.Min(p1, p2)) > r || Math.Max(p0, Math.Max(p1, p2)) < -r);
        }
    }
}
