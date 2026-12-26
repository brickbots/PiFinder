import pytest

from PiFinder.equipment import Equipment, Eyepiece, Telescope, typed_eyepiece


def make_telescope(flip_image: bool, flop_image: bool) -> Telescope:
    return Telescope(
        make="Test",
        name="Scope",
        aperture_mm=200,
        focal_length_mm=1000,
        obstruction_perc=17.0,
        mount_type="alt/az",
        flip_image=flip_image,
        flop_image=flop_image,
        reverse_arrow_a=False,
        reverse_arrow_b=False,
    )


@pytest.mark.unit
class TestActiveTelescopeOrientation:
    """Equipment.active_telescope_image_orientation() flag resolution."""

    def test_no_active_telescope_returns_no_mirror(self):
        equipment = Equipment(telescopes=[], eyepieces=[])
        assert equipment.active_telescope_image_orientation() == (False, False)

    def test_active_telescope_flags_are_returned(self):
        equipment = Equipment(
            telescopes=[make_telescope(flip_image=True, flop_image=False)],
            eyepieces=[],
            active_telescope_index=0,
        )
        assert equipment.active_telescope_image_orientation() == (True, False)

    def test_flop_only(self):
        equipment = Equipment(
            telescopes=[make_telescope(flip_image=False, flop_image=True)],
            eyepieces=[],
            active_telescope_index=0,
        )
        assert equipment.active_telescope_image_orientation() == (False, True)


def make_eyepiece(focal_length_mm: float, afov: float, name: str = "EP") -> Eyepiece:
    return Eyepiece(make="Test", name=name, focal_length_mm=focal_length_mm, afov=afov)


def eyepiece_set(active_index: int = 0) -> Equipment:
    return Equipment(
        telescopes=[make_telescope(flip_image=False, flop_image=False)],
        eyepieces=[
            make_eyepiece(9, 82),
            make_eyepiece(20, 68),
            make_eyepiece(31, 82, "Nagler"),
        ],
        active_telescope_index=0,
        active_eyepiece_index=active_index,
    )


@pytest.mark.unit
class TestTypedEyepiece:
    """A focal length typed on the object page (Equipment.use_typed_eyepiece)."""

    def test_match_selects_the_configured_eyepiece(self):
        equipment = eyepiece_set()
        eyepiece = equipment.use_typed_eyepiece(31)
        assert eyepiece.name == "Nagler"
        assert eyepiece.afov == 82
        assert equipment.typed_eyepiece is None
        assert len(equipment.eyepieces) == 3

    def test_match_rounds_a_decimal_focal_length(self):
        equipment = eyepiece_set()
        equipment.eyepieces[2].focal_length_mm = 30.5
        assert equipment.use_typed_eyepiece(31).name == "Nagler"

    def test_active_eyepiece_has_priority_over_other_matches(self):
        equipment = eyepiece_set()
        equipment.add_eyepiece(make_eyepiece(31, 52, "Plossl"))
        plossl = next(e for e in equipment.eyepieces if e.name == "Plossl")
        equipment.set_active_eyepiece(plossl)
        assert equipment.use_typed_eyepiece(31) is plossl

    def test_no_match_is_temporary_and_not_in_the_list(self):
        equipment = eyepiece_set()
        eyepiece = equipment.use_typed_eyepiece(25)
        assert equipment.active_eyepiece is eyepiece
        assert eyepiece.focal_length_mm == 25
        assert eyepiece.afov == 50
        assert eyepiece not in equipment.eyepieces
        saved = equipment.to_dict()
        assert "typed_eyepiece" not in saved
        assert all(e["make"] == "Test" for e in saved["eyepieces"])
        assert equipment.calc_tfov() == pytest.approx(50 / (1000 / 25))

    def test_cycle_never_shows_the_typed_eyepiece(self):
        equipment = eyepiece_set()
        equipment.use_typed_eyepiece(25)
        seen = [equipment.cycle_eyepieces(1).focal_length_mm for _ in range(6)]
        assert seen == [31, 9, 20, 31, 9, 20]

    def test_cycle_goes_to_the_nearest_eyepiece_in_the_key_direction(self):
        equipment = eyepiece_set()
        equipment.use_typed_eyepiece(25)
        assert equipment.cycle_eyepieces(1).focal_length_mm == 31
        equipment.use_typed_eyepiece(25)
        assert equipment.cycle_eyepieces(-1).focal_length_mm == 20
        equipment.use_typed_eyepiece(40)
        assert equipment.cycle_eyepieces(1).focal_length_mm == 9

    def test_selecting_an_eyepiece_ends_the_typed_eyepiece(self):
        equipment = eyepiece_set()
        equipment.use_typed_eyepiece(25)
        equipment.set_active_eyepiece(equipment.eyepieces[1])
        assert equipment.active_eyepiece.focal_length_mm == 20


@pytest.mark.unit
class TestRemoveTypedEyepieces:
    """Typed eyepieces that an older release saved in the eyepiece list."""

    def test_removes_saved_typed_eyepieces(self):
        equipment = eyepiece_set()
        equipment.add_eyepiece(typed_eyepiece(31))
        equipment.add_eyepiece(typed_eyepiece(12))
        assert equipment.remove_typed_eyepieces() == 2
        assert [e.focal_length_mm for e in equipment.eyepieces] == [9, 20, 31]

    def test_keeps_the_active_configured_eyepiece(self):
        equipment = eyepiece_set()
        equipment.add_eyepiece(typed_eyepiece(12))
        equipment.set_active_eyepiece(equipment.eyepieces[2])  # 20 mm
        equipment.remove_typed_eyepieces()
        assert equipment.active_eyepiece.focal_length_mm == 20

    def test_active_typed_eyepiece_goes_to_the_nearest(self):
        equipment = eyepiece_set()
        equipment.add_eyepiece(typed_eyepiece(28))
        typed = next(e for e in equipment.eyepieces if e.make == "Custom")
        equipment.set_active_eyepiece(typed)
        equipment.remove_typed_eyepieces()
        assert equipment.active_eyepiece.name == "Nagler"

    def test_keeps_a_user_eyepiece_named_custom(self):
        equipment = eyepiece_set()
        equipment.add_eyepiece(
            Eyepiece(make="Custom", name="Widefield", focal_length_mm=40, afov=70)
        )
        assert equipment.remove_typed_eyepieces() == 0
