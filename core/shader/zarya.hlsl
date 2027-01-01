// A cathode ray tube for Windows Terminal, steered from inside by Zarya: core/lua/crt.lua, /crt.
//
// How the settings get here. Zarya hides them in the lowest two bits of the colors of the first cells of the first row, six bits
// in a cell. That changes a color by 3 of 255 at most, so nobody sees it, with this shader or without it. The last row has them
// too: a wide character breaks the marks in the first row, and a window that grows takes the last row away for a moment.
// Without the right signs in both (another program) the shader shows the preset DAY, the same as Zarya's default.
//
// The clock comes the same way. `Time` is never read on purpose: Windows Terminal draws without a pause as soon as a shader
// uses it, even if nothing moves. Here a frame is drawn only when Zarya changes something.
//
// `Background` is of no use: with a pixel shader Windows Terminal 1.25 always fills it with zeros, and cells without a color of
// their own have alpha 0. So the background comes with the settings too.

Texture2D shaderTexture;
SamplerState samplerState;

cbuffer PixelShaderSettings
{
    float Time;
    float Scale;
    float2 Resolution; // columns * width of a cell, rows * height of a cell; the texture can be a little bigger
    float4 Background;
};

// The cells: 0 the number of columns, 1-3 signs, 4-5 the number of rows, 6-9 the background, then the settings, then the sum.
#define FIRST 10
#define COUNT 19
#define BLOOM p[0]
#define BURN p[1]
#define SCANLINES p[2]
#define MASK p[3]
#define CURVE p[4]
#define BEZEL p[5]
#define VIGNETTE p[6]
#define PHOSPHOR p[7]
#define KIND p[8]
#define FRINGE p[9]
#define NOISE p[10]
#define FLICKER p[11]
#define BAND p[12]
#define JITTER p[13]
#define POWER p[14]
#define CLOCK_LOW p[15]
#define CLOCK_HIGH p[16]
#define LIGHT p[17]
#define SPREAD p[18]

static const float DAY[COUNT] = { 18, 26, 14, 0, 0, 0, 18, 0, 0, 0, 4, 0, 0, 0, 63, 0, 0, 32, 30 };
static const float3 BACK = float3(13, 11, 22) / 255;

uint3 raw(float x, float y)
{
    return uint3(shaderTexture.Load(int3(x, y, 0)).rgb * 255 + 0.5);
}
uint six(float at, float2 mark)
{
    // Beside the middle, where a line of a table would stand.
    uint3 c = raw((at + 0.35) * mark.x, mark.y) & 3;
    return c.r | c.g << 2 | c.b << 4;
}

// Light behaves linearly, colors do not. Two is close enough to 2.2.
float3 light(float3 c) { return c * c; }

float hash(float2 v)
{
    float3 a = frac(v.xyx * 0.1031);
    a += dot(a, a.yzx + 33.33);
    return frac((a.x + a.y) * a.z);
}

float3 screen(float2 at, float3 back)
{
    float4 c = shaderTexture.SampleLevel(samplerState, at, 0);
    return c.rgb + back * (1 - c.a);
}

// A bent picture falls between the pixels. Catmull-Rom in five samples keeps the letters sharp.
float3 sharp(float2 px, float2 size, float3 back)
{
    float2 mid = floor(px - 0.5) + 0.5, f = px - mid;
    float2 w0 = f * (-0.5 + f * (1 - 0.5 * f)), w1 = 1 + f * f * (-2.5 + 1.5 * f);
    float2 w2 = f * (0.5 + f * (2 - 1.5 * f)), w3 = f * f * (-0.5 + 0.5 * f);
    float2 w12 = w1 + w2, a = (mid - 1) / size, b = (mid + w2 / w12) / size, c = (mid + 2) / size;
    float3 sum = screen(b, back) * w12.x * w12.y;
    sum += screen(float2(b.x, a.y), back) * w12.x * w0.y + screen(float2(b.x, c.y), back) * w12.x * w3.y;
    sum += screen(float2(a.x, b.y), back) * w0.x * w12.y + screen(float2(c.x, b.y), back) * w3.x * w12.y;
    return saturate(sum / (w12.x * w12.y + w12.x * (w0.y + w3.y) + w12.y * (w0.x + w3.x)));
}

// The color of the phosphor for a brightness, dark to bright. The brightest is nearly white in every one of them.
float3 phosphor(uint kind, float l)
{
    // Gray olive that burns yellow.
    float3 tint = lerp(float3(0.90, 1.00, 0.42), float3(0.97, 1.00, 0.72), smoothstep(0.12, 0.60, l)), hot = float3(1, 1, 0.66);
    if (kind == 1) { tint = float3(0.16, 1.00, 0.36); hot = float3(0.82, 1, 0.86); }
    if (kind == 2) { tint = float3(1.00, 0.62, 0.10); hot = float3(1, 0.93, 0.70); }
    if (kind == 3) { tint = float3(0.50, 0.80, 1.00); hot = float3(0.95, 0.99, 1); }
    if (kind == 4)
    {
        // Zarya's dawn: violet, pink, coral, amber, gold.
        tint = lerp(float3(0.50, 0.30, 1.00), float3(1.00, 0.24, 0.55), smoothstep(0.10, 0.40, l));
        tint = lerp(tint, float3(1.00, 0.50, 0.28), smoothstep(0.36, 0.62, l));
        tint = lerp(tint, float3(1.00, 0.84, 0.42), smoothstep(0.60, 0.88, l));
        hot = float3(1, 0.96, 0.86);
    }
    return lerp(tint, hot, smoothstep(0.72, 1.0, l)) * l;
}

float4 main(float4 pos : SV_POSITION, float2 tex : TEXCOORD) : SV_TARGET
{
    float2 size;
    shaderTexture.GetDimensions(size.x, size.y);

    // ---- the settings
    float p[COUNT];
    float2 cell = float2(9, 19) * Scale;
    float3 back = BACK;
    bool told = false;
    int i, side;
    [unroll] for (i = 0; i < COUNT; i++) p[i] = 0;
    [loop] for (side = 0; side < 2 && !told; side++)
    {
        float2 mark = float2(0, side * (Resolution.y - 1));
        uint3 zero = raw(1, mark.y);
        uint columns = (zero.r & 7) | (zero.g & 7) << 3 | (zero.b & 15) << 6;
        mark.x = Resolution.x / max(columns, 1);
        [branch] if (columns > FIRST + COUNT && six(1, mark) == 0x2d && six(2, mark) == 0x13 && six(3, mark) == 0x3a)
        {
            uint a = six(4, mark), b = six(5, mark), sum = a + b;
            cell = float2(mark.x, Resolution.y / max(a | b << 6, 1));
            uint4 c = uint4(six(6, mark), six(7, mark), six(8, mark), six(9, mark));
            back = float3(c.x | (c.y & 3) << 6, c.y >> 2 | (c.z & 15) << 4, c.z >> 4 | c.w << 2) / 255;
            sum += c.x + c.y + c.z + c.w;
            [loop] for (i = 0; i < COUNT; i++)
            {
                uint v = six(FIRST + i, mark);
                p[i] = v;
                sum += v * (i + 1);
            }
            told = (sum & 63) == six(FIRST + COUNT, mark);
        }
    }
    if (!told)
    {
        cell = float2(9, 19) * Scale;
        back = BACK;
        [unroll] for (i = 0; i < COUNT; i++) p[i] = DAY[i];
    }
    uint kind = KIND;
    float clock = CLOCK_LOW + CLOCK_HIGH * 64; // 30 in a second
    [unroll] for (i = 0; i < COUNT; i++) p[i] /= 63;

    // ---- the glass: `at` is the place in the picture, from 0 to 1
    float2 v = tex * 2 - 1;
    v *= 1 + 0.045 * BEZEL;
    v *= 1 + v.yx * v.yx * float2(0.055, 0.085) * CURVE;
    float2 at = v * 0.5 + 0.5;
    bool bent = CURVE + BEZEL > 0;
    float2 px = at * size;

    // Switched on: a line, then the picture opens.
    float open = 1;
    [branch] if (POWER < 1)
    {
        float wide = saturate(POWER * 4), high = saturate(POWER * 1.6 - 0.25);
        high = max(high * high * (3 - 2 * high), 2 / size.y);
        px = ((v / float2(max(wide, 0.01), high)) * 0.5 + 0.5) * size;
        open = all(abs(v) < float2(wide, high));
        bent = true;
    }

    // Outside of the picture lies the frame, and the picture is mirrored in it.
    float2 half_size = size * 0.5, off = px - half_size;
    float corner = (BEZEL + CURVE > 0 ? 30 : 9) * Scale * saturate((BEZEL + CURVE + VIGNETTE) * 4);
    float2 q = abs(off) - half_size + corner;
    float edge = length(max(q, 0)) + min(max(q.x, q.y), 0) - corner; // below zero inside
    float inside = saturate(0.5 - edge) * open;
    float2 behind = max(abs(off) - half_size, 0);
    float2 seen = px - sign(off) * behind * 2;

    if (JITTER > 0)
    {
        float line_of = floor(px.y / (2 * Scale));
        float slip = (hash(float2(line_of, clock)) - 0.5) * 1.1 + (hash(float2(clock, 7)) > 0.93 ? sin(px.y / size.y * 9 + clock) * 5 : 0);
        px.x += slip * JITTER * Scale;
        seen.x += slip * JITTER * Scale;
        bent = true;
    }

    // ---- the picture itself
    float3 c;
    [branch] if (bent) c = sharp(px, size, back);
    else c = screen(tex, back);
    [branch] if (FRINGE > 0)
    {
        float2 split = (v * 0.8 + float2(0.5, 0)) * FRINGE * 1.6 * Scale;
        c.r = screen((px + split) / size, back).r;
        c.b = screen((px - split) / size, back).b;
    }
    [branch] if (told && (px.y < cell.y || px.y > Resolution.y - cell.y) && px.x < (FIRST + COUNT + 1) * cell.x)
    {
        // The hidden settings go out of the picture.
        float3 q = px.x < cell.x ? float3(8, 8, 16) : 4;
        c = (floor(c * 255 / q + 0.01) * q + fmod(round(back * 255), q)) / 255;
    }
    float3 own = light(c);
    float3 floor_light = light(back);

    // ---- glow. One pass is all there is, so every pixel gathers it by itself: a dense circle close by, and a net further away.
    // The net is tied to the cells of the text. So the glow has no grain, and it moves with the lines when they scroll.
    float3 near = 0, far = 0;
    float4 sides = 0;
    float middle = 0;
    [branch] if (BLOOM > 0)
    {
        float total = 0;
        int x, y;
        [loop] for (y = -1; y <= 1; y++)
        {
            [loop] for (x = -1; x <= 1; x++)
            {
                float w = exp(-0.42 * (x * x + y * y));
                float3 s = shaderTexture.SampleLevel(samplerState, (seen + float2(x, y) * 1.7 * Scale) / size, 0).rgb;
                near += s * s * w;
                total += w;
                float l = max(s.r, max(s.g, s.b));
                if (x == 0 && y == 0) middle = l;
                sides += l * float4(x < 0 && y == 0, x > 0 && y == 0, y < 0 && x == 0, y > 0 && x == 0);
            }
        }
        near /= total;

        float2 net = cell * float2(0.5, 0.25), mid = floor(seen / net);
        float reach = lerp(0.65, 0.16, SPREAD) / (net.y * net.y) * (net.x * net.y);
        total = 0;
        [loop] for (y = -5; y <= 5; y++)
        {
            float2 node;
            node.y = mid.y + y;
            float shift = frac(node.y * 0.5) * 0.5 + 0.25; // every other row lies between the points of the one above
            [loop] for (x = -4; x <= 4; x++)
            {
                node.x = mid.x + x;
                float2 spot = (node + float2(shift, 0.5)) * net, d = (spot - seen) / net.y;
                float r = dot(d, d);
                float w = max(exp(-reach * r * 0.5) - 0.018, 0);
                [branch] if (w > 0)
                {
                    float3 s = shaderTexture.SampleLevel(samplerState, spot / size, 0).rgb;
                    float3 l = s * s;
                    far += l * (0.35 + 1.3 * max(l.r, max(l.g, l.b))) * w;
                    total += w;
                }
            }
        }
        far /= max(total, 0.001);
    }

    // ---- light on the glass
    float peak = max(own.r, max(own.g, own.b));
    float hot = smoothstep(0.45, 1.0, peak) * BURN;
    // Quiet text steps back a little, so that the bright one has room above it.
    float3 sum = own * (1 - 0.22 * BURN * (1 - smoothstep(0.2, 0.9, peak)));
    sum += hot * own * 0.55;
    float3 glow = near * 0.55 * BLOOM + far * 2.6 * BLOOM;
    // Beside a big bright plate it stays darker than the plate itself.
    glow /= 1 + 1.1 * max(glow.r, max(glow.g, glow.b));
    // A bright plate keeps its color, and dark letters on it stay dark: they have light on both sides, the air around it only on one.
    float between = smoothstep(0.08, 0.30, max(min(sides.x, sides.y), min(sides.z, sides.w)) - middle);
    glow *= 1 - max(0.85 * saturate(peak), 0.97 * between);
    sum *= 1 - 0.6 * between * smoothstep(0.75, 0.25, peak) * smoothstep(0.45, 0.65, max(near.r, max(near.g, near.b)));
    sum += glow;
    // More light than a color can hold spills over into the other two: that is what makes it look brighter than white.
    float most = max(sum.r, max(sum.g, sum.b));
    if (most > 1) sum = lerp(sum / most, 1, (1 - exp(1 - most)) * (0.35 + 0.65 * BURN));

    [branch] if (PHOSPHOR > 0)
    {
        float3 s = sqrt(sum);
        // A saturated color counts for more than the eye gives it, or violet and pink would drown.
        float l = lerp(dot(s, float3(0.30, 0.59, 0.11)), max(s.r, max(s.g, s.b)), 0.45);
        // One color has only its brightness to tell things apart, so the quiet ones must not sink.
        l = pow(l, 0.88);
        float3 one = phosphor(kind, l) + 0.012 * phosphor(kind, 0.5);
        sum = lerp(sum, one * one, PHOSPHOR);
    }

    // ---- the tube
    float strong = sqrt(saturate(max(sum.r, max(sum.g, sum.b))));
    if (SCANLINES > 0)
    {
        // A whole number of lines in a row of text, so every row looks the same.
        float lines = max(round(cell.y / (3 * Scale)), 1);
        float wave = 0.5 - 0.5 * cos(6.2831853 * px.y / cell.y * lines);
        float dark = SCANLINES * lerp(0.95, 0.45, strong);
        sum *= (1 - dark * (1 - wave)) * (1 + 0.42 * SCANLINES);
    }
    if (MASK > 0)
    {
        float3 grille = abs(frac(pos.x / (3 * max(1, round(Scale))) + float3(0, 0.6667, 0.3333)) - 0.5) * 2;
        sum *= lerp(1, saturate(grille * 1.7 - 0.25), MASK * 0.75) * (1 + 0.75 * MASK);
    }
    if (VIGNETTE > 0)
    {
        float2 e = saturate(tex * (1 - tex) * 4);
        sum *= lerp(1, pow(e.x * e.y, 0.28), VIGNETTE * 0.85);
    }
    if (BAND > 0)
    {
        float y = frac(tex.y - clock / 256), beam = smoothstep(0.70, 0.96, y) * smoothstep(1.0, 0.96, y);
        sum = sum * (1 + BAND * (0.6 * beam - 0.06)) + BAND * 0.007 * beam;
    }
    if (FLICKER > 0) sum *= 1 - FLICKER * (0.10 * hash(float2(clock, 3)) + 0.05 * (clock % 2));
    if (NOISE > 0)
    {
        float grain = hash(floor(pos.xy / max(1, round(Scale))) + float2(clock * 17 % 977, clock * 31 % 911)) - 0.5;
        sum += grain * NOISE * (0.012 + 0.16 * sum);
    }
    sum *= 0.5 + LIGHT * 63 / 64;
    if (POWER < 1) sum = sum * (1 + 2.5 * (1 - POWER)) + (1 - POWER) * (1 - POWER) * 0.8;

    // ---- the frame around it
    float3 frame = 0;
    [branch] if (BEZEL > 0 && inside < 1)
    {
        float out_by = length(behind) / Scale;
        float up = saturate(0.5 - 0.5 * v.y);
        frame = lerp(float3(0.0025, 0.0022, 0.0035), float3(0.012, 0.011, 0.016), up * up) * saturate(out_by * 0.4);
        float3 shine = near * 0.25 + far * 1.5;
        if (PHOSPHOR > 0) { float l = sqrt(dot(shine, 0.4)); float3 one = phosphor(kind, l); shine = lerp(shine, one * one, PHOSPHOR); }
        frame = (frame + shine * exp(-out_by * 0.10) * 0.9) * BEZEL;
    }
    sum = lerp(frame, sum, inside);

    // A dither smaller than one step takes the bands out of the dark slopes.
    float3 result = sqrt(saturate(sum));
    if (BLOOM + VIGNETTE + BEZEL > 0) result += (hash(pos.xy) - 0.5) / 255;
    return float4(result, 1);
}
