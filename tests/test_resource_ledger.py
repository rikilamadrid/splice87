import gzip
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import resource_ledger as L
import scratch
import storage_plan as S


class Reservations(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {'FILM_EDITOR_HOME': self.tmp.name})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_reservations_prevent_concurrent_exhaustion(self):
        with mock.patch('shutil.disk_usage') as du:
            du.return_value.free = 50 * S.GiB
            t1 = L.reserve('a', 'Film', 20 * S.GiB)
            with self.assertRaises(ValueError):
                L.reserve('b', 'Film', 20 * S.GiB)      # 50 - 20 - 20 = 10 < 20 headroom
            L.release(t1)
            L.reserve('b', 'Film', 20 * S.GiB)

    def test_reservations_preserve_an_explicit_volume_floor(self):
        with mock.patch('shutil.disk_usage') as du:
            du.return_value.free = 110 * S.GiB
            token = L.reserve('a', 'Film', 6 * S.GiB, floor_gib=100)
            with self.assertRaisesRegex(ValueError, '100.0 GiB headroom'):
                L.reserve('b', 'Film', 6 * S.GiB, floor_gib=100)
            L.release(token)
            L.reserve('b', 'Film', 6 * S.GiB, floor_gib=100)

    def test_dead_process_reservation_expires(self):
        with mock.patch('shutil.disk_usage') as du:
            du.return_value.free = 50 * S.GiB
            L.reserve('a', 'Film', 25 * S.GiB)
            path = S.home() / 'reservations.json'
            rows = json.loads(path.read_text()); rows[0]['pid'] = 999999
            path.write_text(json.dumps(rows))
            L.reserve('b', 'Film', 25 * S.GiB)

    def _rows(self):
        return json.loads((S.home() / 'reservations.json').read_text())

    def _set(self, **fields):
        path = S.home() / 'reservations.json'
        rows = json.loads(path.read_text())
        for k, v in fields.items():
            if v is None:
                rows[0].pop(k, None)
            else:
                rows[0][k] = v
        path.write_text(json.dumps(rows))

    def test_a_claim_records_its_claimants_pid_and_start_time(self):
        with mock.patch('shutil.disk_usage') as du:
            du.return_value.free = 50 * S.GiB
            L.reserve('a', 'Film', 1 * S.GiB)
            row = self._rows()[0]
            self.assertTrue(row['pid'] and row['pid_started'])
            self.assertEqual([c['identity'] for c in L.claims()], ['live'])

    def test_a_reused_pid_neither_keeps_nor_steals_a_claim(self):
        # The recorded pid now belongs to another process (this one, with another start time): the claim is gone.
        with mock.patch('shutil.disk_usage') as du:
            du.return_value.free = 50 * S.GiB
            L.reserve('a', 'Film', 25 * S.GiB)
            self._set(pid=os.getpid(), pid_started='Thu Jan  1 00:00:00 1970')
            self.assertEqual(L.claims(), [])
            L.reserve('b', 'Film', 25 * S.GiB)          # the space of the vanished claimant is free again

    def test_a_live_claimant_with_the_recorded_start_time_keeps_its_claim(self):
        with mock.patch('shutil.disk_usage') as du:
            du.return_value.free = 50 * S.GiB
            L.reserve('a', 'Film', 25 * S.GiB)
            import session
            self._set(pid=os.getpid(), pid_started=session.proc(os.getpid())[1])
            with self.assertRaises(ValueError):
                L.reserve('b', 'Film', 25 * S.GiB)

    def test_a_legacy_claim_without_start_time_is_kept_while_its_pid_lives_and_reported_unverified(self):
        with mock.patch('shutil.disk_usage') as du:
            du.return_value.free = 50 * S.GiB
            L.reserve('a', 'Film', 25 * S.GiB)
            self._set(pid=os.getpid(), pid_started=None, harness=None)
            self.assertEqual([c['identity'] for c in L.claims()], ['unverified'])
            with self.assertRaises(ValueError):
                L.reserve('b', 'Film', 25 * S.GiB)
            self._set(pid=999999)                         # its pid is gone: the legacy claim expires as before
            L.reserve('b', 'Film', 25 * S.GiB)

    def test_a_killed_job_frees_its_space_though_its_harness_lives(self):
        """A real job process reserves and is killed with SIGKILL (no release): its claim expires at once, whatever the
        harness that started it (this test's own) is doing."""
        import subprocess
        scripts = str(Path(L.__file__).resolve().parent)
        job = subprocess.Popen([sys.executable, '-c',
                                'import sys, time; sys.path.insert(0, sys.argv[1]); import resource_ledger as L; '
                                'L.reserve("job", "Film", 1024, space_override=True); print("reserved", flush=True); '
                                'time.sleep(60)', scripts], stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(job.stdout.readline().strip(), 'reserved')
            row = self._rows()[0]
            self.assertEqual(row['pid'], job.pid, 'the claim belongs to the reserving process')
            self.assertEqual([c['identity'] for c in L.claims()], ['live'])
        finally:
            job.kill()                                   # our own child, ended like a crash
            job.wait()
            job.stdout.close()
        self.assertEqual(L.claims(), [])

    def test_a_detached_job_keeps_its_claim_after_its_harness_is_gone(self):
        with mock.patch('shutil.disk_usage') as du:
            du.return_value.free = 50 * S.GiB
            L.reserve('a', 'Film', 25 * S.GiB)
            self.assertEqual(self._rows()[0]['pid'], os.getpid())
            self._set(harness={'pid': 999999, 'pid_started': 'x', 'harness': 'codex'})
            self.assertEqual([c['identity'] for c in L.claims()], ['live'])
            with self.assertRaises(ValueError):
                L.reserve('b', 'Film', 25 * S.GiB)

    def test_a_zombie_claimant_holds_nothing(self):
        with mock.patch('shutil.disk_usage') as du:
            du.return_value.free = 50 * S.GiB
            L.reserve('a', 'Film', 25 * S.GiB)
            with mock.patch('session.proc_status', return_value={'state': 'zombie', 'why': 'exited'}):
                self.assertEqual(L.claims(), [])

    def test_a_claimant_ps_cannot_describe_is_kept(self):
        with mock.patch('shutil.disk_usage') as du:
            du.return_value.free = 50 * S.GiB
            L.reserve('a', 'Film', 25 * S.GiB)
            with mock.patch('session.proc_status', return_value={'state': 'unknown', 'why': 'ps refused'}):
                self.assertEqual(len(L.claims()), 1)       # fail closed: an unreadable process keeps its claim

    def test_claim_is_released_even_when_the_job_fails(self):
        with mock.patch('shutil.disk_usage') as du:
            du.return_value.free = 50 * S.GiB
            with self.assertRaises(RuntimeError):
                with L.claim('motion_kit', 'card', 10 * S.GiB):
                    self.assertEqual(len(json.loads((S.home() / 'reservations.json').read_text())), 1)
                    raise RuntimeError('renderer crashed')
            self.assertEqual(json.loads((S.home() / 'reservations.json').read_text()), [])

    def test_a_second_render_sees_the_first_ones_space_as_taken(self):
        with mock.patch('shutil.disk_usage') as du:
            du.return_value.free = 45 * S.GiB
            with L.claim('motion_kit', 'a', 20 * S.GiB):
                with self.assertRaises(ValueError):
                    with L.claim('motion_kit', 'b', 10 * S.GiB):
                        pass

    def test_nonsense_sizes_refused(self):
        for bad in (0, -5, float('nan'), 1 << 60):
            with self.assertRaises(ValueError):
                L.reserve('a', 'Film', bad)

    def test_job_scratch_claims_and_releases_its_budget(self):
        root = Path(self.tmp.name) / 'jobs'
        with mock.patch('storage.gate', return_value={'floor_gib': 20}), mock.patch.dict(os.environ, {'SPLICE87_SCRATCH_ROOT': str(root)}):
            with scratch.job_dir('sim', budget_gib=0.5, quiet=True):
                rows = json.loads((S.home() / 'reservations.json').read_text())
                self.assertEqual([r['production'] for r in rows], ['sim'])
            self.assertEqual(json.loads((S.home() / 'reservations.json').read_text()), [])


class GraphicsRetention(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.prod = Path(self.tmp.name) / 'film'
        for name in ('card_v01', 'card_v02', 'card_v03', 'map_v01'):
            d = self.prod / 'graphics' / name
            d.mkdir(parents=True)
            (d / (name + '.mov')).write_bytes(b'm' * 100)

    def tearDown(self):
        self.tmp.cleanup()

    def test_older_versions_are_planned_never_the_newest_or_singletons(self):
        r = L.graphics_retention(self.prod)
        self.assertEqual(sorted(Path(x['folder']).name for x in r['plan']), ['card_v01', 'card_v02'])
        self.assertEqual(r['releasable_bytes'], 200)

    def test_premiere_reference_by_exact_path_protects(self):
        used = (self.prod / 'graphics/card_v01/card_v01.mov').resolve()
        (self.prod / 'cut.prproj').write_bytes(gzip.compress(('<ActualMediaFilePath>%s</ActualMediaFilePath>' % used).encode()))
        r = L.graphics_retention(self.prod)
        self.assertEqual([Path(x['folder']).name for x in r['plan']], ['card_v02'])
        self.assertEqual(r['protected'][0]['referenced'], ['card_v01.mov'])

    def test_aep_reference_by_name_protects(self):
        (self.prod / 'comp.aep').write_bytes(b'xx Card_V02.MOV xx')
        self.assertEqual([Path(x['folder']).name for x in L.graphics_retention(self.prod)['plan']], ['card_v01'])


if __name__ == '__main__':
    unittest.main()
