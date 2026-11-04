import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import drawing
from main import build_cad_params
from models import CADRequest


class WorkshopRulesTest(unittest.TestCase):
    def test_notes_are_current_deduplicated_and_manual_text_preserved(self):
        request = CADRequest(frame_assembly='框套分体', installation_method='拉片安装', glass_spec='6mm',
                             sm='客户手写备注\n玻璃规格=6mm\n拉片安装')
        info, _, _ = build_cad_params(request)
        self.assertIn('客户手写备注', info['BZ'])
        for line in ('框套分体', '拉片安装', '玻璃规格=6mm'):
            self.assertEqual(info['BZ'].splitlines().count(line), 1)
        changed = request.model_copy(update={'frame_assembly': '框套一体', 'installation_method': '', 'glass_spec': '', 'sm': '客户手写备注'})
        notes = build_cad_params(changed)[0]['BZ']
        self.assertIn('框套一体', notes)
        self.assertNotIn('框套分体', notes)
        self.assertNotIn('拉片安装', notes)
        self.assertNotIn('玻璃规格=', notes)

    def test_template_cache_tracks_replacement_path_and_removal(self):
        with tempfile.TemporaryDirectory() as folder:
            first = Path(folder) / 'first.dxf'
            second = Path(folder) / 'second.dxf'
            first.write_text('first', encoding='utf-8')
            second.write_text('second', encoding='utf-8')
            with patch.object(drawing, 'TEMPLATE_PATH', str(first)):
                self.assertEqual(drawing._get_cached_template(), 'first')
                first.write_text('updated template', encoding='utf-8')
                self.assertEqual(drawing._get_cached_template(), 'updated template')
            with patch.object(drawing, 'TEMPLATE_PATH', str(second)):
                self.assertEqual(drawing._get_cached_template(), 'second')
                second.unlink()
                self.assertIsNone(drawing._get_cached_template())

    def test_view_titles_are_above_transom_and_actual_dxf_is_generated(self):
        original = drawing.EzdxfDrawer.draw_text
        for shape in ('矩形气窗', '弧形气窗'):
            captured = {}
            def record(drawer, text, position, height, layer):
                if text in ('正面', '背面'):
                    captured[text] = position
                return original(drawer, text, position, height, layer)
            request = CADRequest(dw=1400, dh=2100, sel_qc='玻璃', qc_height=900, qc_shape=shape,
                                 has_outer=False, has_inner=False)
            with patch.object(drawing.EzdxfDrawer, 'draw_text', record):
                message, buffer = drawing.run_integrated_system(*build_cad_params(request))
            self.assertIsNotNone(buffer, message)
            self.assertEqual(set(captured), {'正面', '背面'})
            self.assertTrue(all(point[1] >= 3300 for point in captured.values()), captured)
            if os.environ.get('WORKSHOP_ARTIFACTS'):
                folder = Path(os.environ['WORKSHOP_ARTIFACTS'])
                folder.mkdir(parents=True, exist_ok=True)
                value = buffer.getvalue()
                (folder / f'{shape}.dxf').write_bytes(value.encode('utf-8') if isinstance(value, str) else value)


if __name__ == '__main__':
    unittest.main()
