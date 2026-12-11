#include "jpge.h"
#include <stdint.h>
#include <string.h>

extern "C" size_t k10_encode(const uint8_t *pixels, uint8_t *output,
                            size_t capacity, uint8_t *scratch, size_t scratch_size,
                            unsigned width, unsigned height, int quality) {
    jpge::output_stream stream{output, capacity, 0, scratch, scratch_size};
    jpge::params params;
    params.m_quality = quality;
    jpge::jpeg_encoder encoder;
    if (!encoder.init(&stream, width, height, 3, params)) {
        return 0;
    }

    uint8_t row[320 * 3];
    for (unsigned y = 0; y < height; ++y) {
        uint8_t *rgb = row;
        for (unsigned x = 0; x < width; ++x) {
            // The K10 camera delivers RGB565 with the most significant byte first.
            const uint8_t high = *pixels++;
            const uint8_t low = *pixels++;
            const unsigned red = high >> 3;
            const unsigned green = ((high & 7) << 3) | (low >> 5);
            const unsigned blue = low & 31;
            *rgb++ = (red << 3) | (red >> 2);
            *rgb++ = (green << 2) | (green >> 4);
            *rgb++ = (blue << 3) | (blue >> 2);
        }
        if (!encoder.process_scanline(row)) {
            return 0;
        }
    }
    return encoder.process_scanline(nullptr) ? stream.size : 0;
}

// The .mpy linker cannot import these routines from the resident firmware.
extern "C" void *memcpy(void *dst, const void *src, size_t size) {
    auto *out = static_cast<uint8_t *>(dst);
    auto *in = static_cast<const uint8_t *>(src);
    for (size_t i = 0; i < size; ++i) {
        out[i] = in[i];
    }
    return dst;
}

extern "C" void *memset(void *dst, int value, size_t size) {
    auto *out = static_cast<uint8_t *>(dst);
    for (size_t i = 0; i < size; ++i) {
        out[i] = static_cast<uint8_t>(value);
    }
    return dst;
}
