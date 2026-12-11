"""Adapt esp32-camera v2.0.16 jpge to a bounded, allocation-free output buffer."""

from pathlib import Path
import sys


def replace_once(source, old, new):
    if source.count(old) != 1:
        raise ValueError(f"Unexpected upstream jpge source: {old}")
    return source.replace(old, new)


def prepare(source, output):
    conversions = source / "conversions"
    header = (conversions / "private_include/jpge.h").read_text()
    impl = (conversions / "jpge.cpp").read_text()
    # The encoder has a single, fixed workspace and no libc/IDF heap dependency.
    header = replace_once(header, """            virtual ~output_stream() { };
            virtual bool put_buf(const void* Pbuf, int len) = 0;
            virtual uint get_size() const = 0;""", """            uint8 *data;
            uint capacity;
            uint size;
            uint8 *scratch;
            uint scratch_size;
            bool put_buf(const void *buf, int len);""")
    impl = replace_once(impl, '#include <malloc.h>\n#include "esp_heap_caps.h"\n', "")
    start = impl.index("    static inline void *jpge_malloc")
    end = impl.index("    // Various JPEG enums", start)
    impl = impl[:start] + """    bool output_stream::put_buf(const void *buf, int len)
    {
        if (len < 0 || static_cast<uint>(len) > capacity - size) return false;
        memcpy(data + size, buf, len);
        size += len;
        return true;
    }

""" + impl[end:]
    impl = replace_once(impl, """        if ((m_mcu_lines[0] = static_cast<uint8*>(jpge_malloc(m_image_bpl_mcu * m_mcu_y))) == NULL) {
            return false;
        }""", """        if (static_cast<uint>(m_image_bpl_mcu * m_mcu_y) > m_pStream->scratch_size) {
            return false;
        }
        m_mcu_lines[0] = m_pStream->scratch;""")
    impl = replace_once(impl, "        jpge_free(m_mcu_lines[0]);\n", "")
    (output / "jpge.h").write_text(header)
    (output / "jpge.cpp").write_text(impl)


if __name__ == "__main__":
    prepare(Path(sys.argv[1]), Path(sys.argv[2]))
