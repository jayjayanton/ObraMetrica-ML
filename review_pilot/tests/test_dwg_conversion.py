"""Adapter boundaries; smoke_dwg.py separately exercises real native conversion."""
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dwg_conversion as dwg


class DwgConversionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source_data = b"AC1015" + b"synthetic DWG source bytes"
        self.source = self.root / "customer_plan.dwg"
        self.source.write_bytes(self.source_data)
        self.converter = self.root / "cad/bin/dwg2dxf"
        self.converter.parent.mkdir(parents=True)
        self.converter.write_text("#!/bin/sh\nexit 0\n")
        self.converter.chmod(0o700)
        self.env = patch.dict(os.environ, {"OBRA_CAD_DIR": str(self.root / "cad"),
                                          "DWG_CONVERTER_PATH": ""})
        self.env.start()
        self.addCleanup(self.env.stop)
        # Only native conversion and geometry extraction are replaced here.
        # File handling, provenance, limits and temporary cleanup remain real.
        self.converted_data = b"converted DXF bytes"
        self.analyze = Mock(side_effect=lambda path, **kwargs: {
            "metadata": {"source": path.name,
                         "source_sha256": hashlib.sha256(path.read_bytes()).hexdigest()},
            "rooms": [{"reviewed": False}],
        })
        self.engine = patch.dict(sys.modules, {"engine": SimpleNamespace(analyze=self.analyze)})
        self.engine.start()
        self.addCleanup(self.engine.stop)

    def convert(self, args, **kwargs):
        self.workdir = Path(kwargs["cwd"])
        self.assertEqual(Path(args[-1]).read_bytes(), self.source_data)
        Path(args[args.index("-o") + 1]).write_bytes(self.converted_data)
        return subprocess.CompletedProcess(args, 0)

    def test_original_and_converted_hashes_are_distinct_and_paths_are_private(self):
        with patch.object(dwg.subprocess, "run", side_effect=self.convert) as run:
            result = dwg.analyze_dwg(self.source, metres_per_unit=0.001,
                                     overrides={"walls": "wall"})
        metadata = result["metadata"]
        self.assertEqual(metadata["source"], self.source.name)
        self.assertEqual(metadata["source_format"], "dwg")
        self.assertEqual(metadata["source_sha256"], hashlib.sha256(self.source_data).hexdigest())
        self.assertEqual(metadata["converted_format"], "dxf")
        self.assertEqual(metadata["converted_sha256"], hashlib.sha256(self.converted_data).hexdigest())
        self.assertEqual(run.call_args.args[0][0], str(self.converter))
        self.assertEqual(self.analyze.call_args.kwargs,
                         {"metres_per_unit": 0.001, "overrides": {"walls": "wall"}})
        self.assertFalse(result["scale_confirmed"])
        self.assertFalse(result["rooms"][0]["reviewed"])
        self.assertFalse(self.workdir.exists())

    def test_explicit_converter_path_takes_priority_over_install_dir(self):
        alternate = self.root / "custom-dwg2dxf"
        alternate.write_bytes(self.converter.read_bytes())
        alternate.chmod(0o700)
        with patch.dict(os.environ, {"DWG_CONVERTER_PATH": str(alternate)}):
            with patch.object(dwg.subprocess, "run", side_effect=self.convert) as run:
                dwg.analyze_dwg(self.source)
        self.assertEqual(run.call_args.args[0][0], str(alternate))

    def test_default_install_dir_and_relative_override(self):
        with patch.dict(os.environ, {"OBRA_CAD_DIR": ""}):
            self.assertEqual(dwg.cad_install_dir(), (dwg.ROOT.parent / ".cad").resolve())
        with patch.dict(os.environ, {"OBRA_CAD_DIR": "custom-cad"}):
            self.assertEqual(dwg.cad_install_dir(), Path("custom-cad").resolve())

    def test_missing_converter_fails_before_geometry_analysis(self):
        with patch.dict(os.environ, {"OBRA_CAD_DIR": str(self.root / "missing")}):
            with self.assertRaisesRegex(RuntimeError, "converter unavailable"):
                dwg.analyze_dwg(self.source)
        self.analyze.assert_not_called()

    def test_invalid_input_never_runs_converter(self):
        with patch.object(dwg.subprocess, "run") as run:
            for data in (b"", b"not a DWG", b"AC10", b"AC10zz"):
                with self.subTest(data=data):
                    self.source.write_bytes(data)
                    with self.assertRaises(ValueError):
                        dwg.analyze_dwg(self.source)
            self.source.write_bytes(self.source_data)
            with patch.object(dwg, "MAX_DWG", len(self.source_data) - 1):
                with self.assertRaisesRegex(ValueError, "at most"):
                    dwg.analyze_dwg(self.source)
        run.assert_not_called()
        self.analyze.assert_not_called()

    def test_converter_failure_and_timeout_clean_up(self):
        for error in (subprocess.CalledProcessError(1, "dwg2dxf"),
                      subprocess.TimeoutExpired("dwg2dxf", 45)):
            with self.subTest(error=type(error).__name__):
                with patch.object(dwg.subprocess, "run", side_effect=error) as run:
                    with self.assertRaisesRegex(ValueError, "did not complete"):
                        dwg.analyze_dwg(self.source)
                self.assertFalse(Path(run.call_args.kwargs["cwd"]).exists())
        self.analyze.assert_not_called()

    def test_missing_and_oversized_output_never_reach_geometry_analysis(self):
        with patch.object(dwg.subprocess, "run"):
            with self.assertRaisesRegex(ValueError, "DXF missing"):
                dwg.analyze_dwg(self.source)
        with patch.object(dwg, "MAX_DXF", len(self.converted_data) - 1):
            with patch.object(dwg.subprocess, "run", side_effect=self.convert):
                with self.assertRaisesRegex(ValueError, "size limit"):
                    dwg.analyze_dwg(self.source)
        self.assertFalse(self.workdir.exists())
        self.analyze.assert_not_called()


if __name__ == "__main__":
    unittest.main()
