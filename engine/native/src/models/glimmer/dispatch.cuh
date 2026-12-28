// MR = 2 always. A physical tile contains 32 rows, one warp consumes the pair.
// Keep the previous plans for 9..32 rows. The same integer reduction handles
// short and partial tiles, including the selected last layer and large prompts.
static void compact_glu(const Card& c, const Mat& m, const Act& x, bf16* out, float* peak) {
    const int t = x.T;
#define GL_W2(N,R,W) run_w2<2, N, R, W, E_GLU>(c, m, x, out, FFN, peak)
    if (t <= 8)       GL_W2(1, 8, 1);
    else if (t <= 16) GL_W2(2, 8, 1);
    else if (t <= 24) GL_W2(3, 8, 1);
    else if (t <= 32) GL_W2(2, 8, 2);
    else if (t <= 48) GL_W2(3, 8, 2);
    else if (t <= 64) GL_W2(4, 8, 2);
    else {
        auto cost = [&](int w) { return (t + w - 1) / w * (w + 24); };
        int w = 128;
        for (int v : {112,96,80}) if (cost(v) < cost(w)) w = v;
        if (w == 80) GL_W2(5, 4, 2);
        else if (w == 96) GL_W2(6, 4, 2);
        else if (w == 112) GL_W2(7, 4, 2);
        else GL_W2(8, 4, 2);
    }
#undef GL_W2
}
