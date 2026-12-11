#include "py/dynruntime.h"

size_t k10_encode(const uint8_t *pixels, uint8_t *output, size_t capacity,
                  uint8_t *scratch, size_t scratch_size, unsigned width,
                  unsigned height, int quality);

static bool overlap(const mp_buffer_info_t *a, const mp_buffer_info_t *b) {
    const uintptr_t left = (uintptr_t)a->buf;
    const uintptr_t right = (uintptr_t)b->buf;
    return left <= right ? right - left < a->len : left - right < b->len;
}

static mp_obj_t encode_into(size_t n_args, const mp_obj_t *args) {
    (void)n_args;
    const mp_int_t width = mp_obj_get_int(args[3]);
    const mp_int_t height = mp_obj_get_int(args[4]);
    const mp_int_t quality = mp_obj_get_int(args[5]);
    if (width < 16 || width > 320 || width % 16 != 0 ||
        height < 1 || height > 320 || quality < 1 || quality > 100) {
        mp_raise_ValueError(MP_ERROR_TEXT("invalid JPEG dimensions or quality"));
    }
    mp_buffer_info_t raw, jpeg, scratch;
    mp_get_buffer_raise(args[0], &raw, MP_BUFFER_READ);
    mp_get_buffer_raise(args[1], &jpeg, MP_BUFFER_WRITE);
    mp_get_buffer_raise(args[2], &scratch, MP_BUFFER_WRITE);
    if (raw.len != (size_t)(width * height * 2) || !jpeg.len ||
        scratch.len < (size_t)(width * 16 * 3) || overlap(&raw, &jpeg) ||
        overlap(&raw, &scratch) || overlap(&jpeg, &scratch)) {
        mp_raise_ValueError(MP_ERROR_TEXT("invalid JPEG buffers"));
    }
    return MP_OBJ_NEW_SMALL_INT(k10_encode(raw.buf, jpeg.buf, jpeg.len,
        scratch.buf, scratch.len, width, height, quality));
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(encode_into_obj, 6, 6, encode_into);

mp_obj_t mpy_init(mp_obj_fun_bc_t *self, size_t n_args, size_t n_kw, mp_obj_t *args) {
    MP_DYNRUNTIME_INIT_ENTRY
    mp_store_global(MP_QSTR_encode_into, MP_OBJ_FROM_PTR(&encode_into_obj));
    MP_DYNRUNTIME_INIT_EXIT
}
