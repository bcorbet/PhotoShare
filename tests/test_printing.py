"""Verify physical card dimensions, page packing, and authenticated print preferences."""
import itertools
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from app import create_app
from printing import FORMATS, PAPERS, CONTENTS, options_from, print_plan


class PrintGeometryTests(unittest.TestCase):
    def test_all_combinations_fit_without_rescaling(self):
        for format_name, paper, content in itertools.product(FORMATS, PAPERS, CONTENTS):
            with self.subTest(format=format_name, paper=paper, content=content):
                plan = print_plan(options_from(dict(format=format_name, paper=paper, content=content)))
                spec = plan['spec']
                margin = 0 if plan['actual_stock'] else 12.7
                self.assertLessEqual(plan['columns'] * spec['width_mm'] + (plan['columns']-1)*5 + margin, plan['page_width_mm'] + .001)
                self.assertLessEqual(plan['rows'] * spec['height_mm'] + (plan['rows']-1)*5 + margin, plan['page_height_mm'] + .001)
                expected = 1 if paper == 'card' else 4 if format_name.endswith('3x5') else 2
                self.assertEqual(plan['capacity'], expected)
                self.assertTrue(all(len(page) == expected for page in plan['pages']))

    def test_tent_sizes_describe_the_whole_blank(self):
        self.assertEqual(FORMATS['tent-3x5']['height_mm']/2, 63.5)
        self.assertEqual(FORMATS['tent-4x6']['height_mm']/2, 76.2)
        for name in ('tent-3x5','tent-4x6'):
            self.assertEqual(len(print_plan(options_from(dict(format=name,paper='card')))['pages']), 1)
        self.assertEqual(print_plan(options_from(dict(format='card-3x5',paper='card')))['pages'], [['qr'],['ideas']])

    def test_options_validation_and_bookmark_default(self):
        self.assertEqual(options_from({})['format'], 'bookmark')
        self.assertEqual(options_from(dict(format='card-3x5', preview='folded'))['preview'], 'sheet')
        self.assertEqual(options_from({}, {'format': []})['format'], 'bookmark')
        for field in ('format','paper','content','guides','preview'):
            with self.assertRaises(ValueError):
                options_from({field:'invalid'})


class PrintRoutesTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.config = dict(TESTING=True, DATA_DIR=self.folder.name, ADMIN_PASSWORD='test-host-password', SITE_URL='https://wedding.example.com', GUEST_CODE='OurDay')
        self.client = create_app(self.config).test_client()
        self.client.get('/admin/login')
        with self.client.session_transaction() as session:
            self.csrf = session['csrf']
        self.client.post('/admin/login', data={'csrf':self.csrf,'password':'test-host-password'})
        self.client.get('/admin/print')
        with self.client.session_transaction() as session:
            self.csrf = session['csrf']

    def tearDown(self):
        self.folder.cleanup()

    def test_every_layout_renders_with_current_qr_and_guest_code(self):
        for name, paper, content in itertools.product(FORMATS, PAPERS, CONTENTS):
            with self.subTest(format=name, paper=paper, content=content):
                response = self.client.get('/admin/print', query_string=dict(format=name,paper=paper,content=content))
                self.assertEqual(response.status_code, 200)
                self.assertIn(b'https://wedding.example.com', response.data)
                self.assertIn(b'Wedding code: OurDay', response.data)
                self.assertIn(b'/admin/qr.png', response.data)
                if FORMATS[name]['folded']:
                    self.assertIn(b'flat-tent-back',response.data)
                    self.assertIn(b'Folded tent',response.data)

    def test_preferences_persist_and_preview_queries_do_not_save(self):
        self.client.get('/admin/print?format=tent-3x5')
        self.assertIn(b'format-bookmark',self.client.get('/admin/print').data)
        response = self.client.post('/admin/print/preferences',data=dict(csrf=self.csrf,format='tent-4x6',paper='a4',content='qr',guides='off',preview='folded'))
        self.assertEqual(response.status_code,302)
        fresh = create_app(self.config).test_client()
        fresh.get('/admin/login')
        with fresh.session_transaction() as session:
            token = session['csrf']
        fresh.post('/admin/login', data=dict(csrf=token,password='test-host-password'))
        rendered = fresh.get('/admin/print').data
        self.assertIn(b'format-tent-4x6 paper-a4',rendered)
        self.assertIn(b'guides-off',rendered)
        self.assertIn(b'id="turn-tent"',rendered)
        self.assertEqual(fresh.get('/admin/print?paper=invalid').status_code,400)

    def test_preferences_require_authentication_and_csrf(self):
        anonymous = create_app(self.config).test_client()
        self.assertEqual(anonymous.get('/admin/print').status_code,302)
        self.assertEqual(self.client.post('/admin/print/preferences',data=dict(format='tent-3x5')).status_code,400)
        self.assertEqual(self.client.post('/admin/print/preferences',data=dict(csrf=self.csrf,format='invalid')).status_code,400)

    def test_corrupt_preferences_fall_back_to_bookmark(self):
        database = next(path for path in Path(self.folder.name).glob('*.sqlite*'))
        with sqlite3.connect(database) as db:
            db.execute("INSERT INTO settings(key,value) VALUES('print_preferences',?)",(json.dumps({'format':[]}),))
        self.assertIn(b'format-bookmark',self.client.get('/admin/print').data)
