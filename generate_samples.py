"""Regenerate the sample UiPath output (JSON + PDF + PNG) into data/uipath_output/.
Usage: python generate_samples.py [--overwrite]"""
import sys
from core import mock_data

if __name__ == "__main__":
    made = mock_data.generate_samples(overwrite="--overwrite" in sys.argv)
    print(f"Generated {len(made)} sample invoice(s).")
