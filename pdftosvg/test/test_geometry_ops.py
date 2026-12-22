import pytest
from model.geometry_ops import AxisMap, map_path_d


def test_translate_mlcz():
    d = "M0,0 L10,0 C1,2 3,4 5,6 Z"
    assert map_path_d(d, AxisMap(tx=1, ty=2)) == "M1,2 L11,2 C2,4 4,6 6,8 Z"


def test_translate_hv():
    assert map_path_d("M0,0H5V7", AxisMap(tx=1, ty=2)) == "M1,2H6V9"


def test_translate_rect_form():
    d = "M0,0H10V20H0Z"
    assert map_path_d(d, AxisMap(tx=1.5, ty=-2)) == "M1.5,-2H11.5V18H1.5Z"


def test_translate_zero_and_negative():
    assert map_path_d("M1,1 L2,2", AxisMap(tx=-1, ty=-1)) == "M0,0 L1,1"


def test_translate_rejects_relative_or_arc():
    with pytest.raises(ValueError):
        map_path_d("M0 0a1 1 0 0 1 2 2", AxisMap(tx=1, ty=1))
    with pytest.raises(ValueError):
        map_path_d("M0 0A1 1 0 0 1 2 2", AxisMap(tx=1, ty=1))
