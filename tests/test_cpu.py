import unittest

from backend.modal_app import cpu_threads


class CpuThreadTests(unittest.TestCase):
    def test_vnni_uses_the_smaller_speech_pool(self):
        flags = "processor : 0\nflags\t: avx2 avx512f avx512bw avx512vl avx512_vnni fma\n"
        self.assertEqual(cpu_threads(flags), 12)

    def test_do_not_require_vnni_at_startup(self):
        for cpuinfo in ("", "flags : avx2 fma f16c", "flags: avx512f avx512bw avx512vl avx_vnni",
                        "flags: avx512f avx512_vnni", "model name: avx512f avx512bw avx512vl avx512_vnni"):
            with self.subTest(cpuinfo=cpuinfo):
                self.assertEqual(cpu_threads(cpuinfo), 20)
