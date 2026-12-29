// Find iOS's back arrow in the title bar by its shape.
#include <math.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>

// Where a position in the picture as the user sees it is in the portrait picture.
static void seenToPortrait(int angle, int W, int H, double x, double y, double *px, double *py) {
    switch (angle) {
        case 90: *px = y; *py = H - 1 - x; break;
        case 180: *px = W - 1 - x; *py = H - 1 - y; break;
        case 270: *px = W - 1 - y; *py = x; break;
        default: *px = x; *py = y;
    }
}
static int colourGap(uint32_t a, uint32_t b) {
    return abs((int)(a >> 16 & 255) - (int)(b >> 16 & 255)) + abs((int)(a >> 8 & 255) - (int)(b >> 8 & 255)) +
           abs((int)(a & 255) - (int)(b & 255));
}

// Picks the nearest arrow left of the pointer, else the first. All positions in and out are portrait pixels.
static bool findBack(const uint32_t *pix, int W, int H, int angle, double ptrX, double ptrY, double *outX, double *outY) {
    bool side = angle % 180 != 0;
    int w = side ? H : W, h = side ? W : H;
    double s = (w < h ? w : h) / 1536.0;
    int y0 = lround(36 * s), rows = lround(130 * s), gap = lround(34 * s);
    if (gap < 4) gap = 4;
    double pointer = angle == 90 ? H - 1 - ptrY : angle == 180 ? W - 1 - ptrX : angle == 270 ? ptrY : ptrX;

    uint32_t *seen = malloc((size_t)w * rows * 4);
    uint8_t *ink = calloc((size_t)w * rows, 1);
    int *stack = malloc((size_t)w * rows * sizeof(int));
    if (!seen || !ink || !stack) { free(seen); free(ink); free(stack); return false; }
    for (int y = 0; y < rows; y++) for (int x = 0; x < w; x++) {
        double a, b;
        seenToPortrait(angle, W, H, x, y0 + y, &a, &b);
        seen[y * w + x] = pix[(int)b * W + (int)a];
    }
    for (int y = 0; y < rows; y++) for (int x = gap; x < w - gap; x++) {
        uint32_t *c = seen + y * w + x;
        ink[y * w + x] = colourGap(*c, c[-gap]) > 150 && colourGap(*c, c[-(gap >> 1)]) > 150;
    }

    double first = INFINITY, firstY = 0, near = -INFINITY, nearY = 0;
    for (int i = 0; i < w * rows; i++) {
        if (ink[i] != 1) continue;
        int l = w, r = 0, t = rows, b = 0, top = 0;
        int left[64], right[64]; // tallest arrow accepted is 54 pixels
        for (int k = 0; k < 64; k++) { left[k] = 1 << 20; right[k] = -1; }
        stack[top++] = i; ink[i] = 2;
        int startRow = i / w; // scanning goes top to bottom, so this is the blob's first row
        while (top) {
            int j = stack[--top], x = j % w, y = j / w, k = y - startRow;
            if (x < l) l = x;
            if (x > r) r = x;
            if (y < t) t = y;
            if (y > b) b = y;
            if (k >= 0 && k < 64) { if (x < left[k]) left[k] = x; if (x > right[k]) right[k] = x; }
            for (int dy = -1; dy <= 1; dy++) for (int dx = -1; dx <= 1; dx++) {
                int nx = x + dx, ny = y + dy;
                if (nx < 0 || nx >= w || ny < 0 || ny >= rows || ink[ny * w + nx] != 1) continue;
                ink[ny * w + nx] = 2;
                stack[top++] = ny * w + nx;
            }
        }
        int bw = r - l + 1, bh = b - t + 1;
        if (bh < 28 * s || bh > 54 * s || bh > 64 || bw < bh * 0.42 || bw > bh * 0.75) continue;
        bool ok = true;
        for (int k = 0; k < bh && ok; k++) {
            double want = fabs(k - (bh - 1) / 2.0) / (bh / 2.0) * (bw * 0.75);
            if (fabs(left[k] - l - want) > bw * 0.25 || right[k] - left[k] > bw * 0.6) ok = false;
        }
        if (!ok) continue;
        double cx = (l + r) / 2.0, cy = y0 + (t + b) / 2.0;
        if (cx < first) { first = cx; firstY = cy; }
        if (cx <= pointer + 40 && cx > near) { near = cx; nearY = cy; }
    }
    free(seen); free(ink); free(stack);
    if (isinf(near)) { near = first; nearY = firstY; }
    if (isinf(near)) return false;
    seenToPortrait(angle, W, H, near, nearY, outX, outY);
    return true;
}
