"""Component authoring tests — must run as a SEPARATE pytest invocation.

These exercise the NodeAuthoring C++ SCS path (see docs/PRD-AddComponentToBlueprint.md).
They do not crash UE in isolation, but combining them with the rest of test_integration.py
in one run pushes UE 5.7 over an internal accumulation threshold and crashes the editor
around the 12th BP cycle. Restart the test editor between runs of these two files.

Run:
    pytest tests/test_components.py -v
"""

import time
import unittest

from _shared import (
    IntegrationBase,
    _write, _delete_test_bp,
    _content_text, _is_success,
)


class TestComponents(IntegrationBase):
    """Component authoring via NodeAuthoring C++ SCS path.

    See docs/PRD-AddComponentToBlueprint.md for the design rationale —
    these tests exist to guard the C++ replacement of the
    SubobjectDataSubsystem path that crashed UE 5.7 on BP delete.
    """

    def test_add_static_mesh_component(self):
        result = _write("add_component", {
            "component_class": "/Script/Engine.StaticMeshComponent",
            "component_name": "Mesh",
        })
        self.assertTrue(_is_success(result), _content_text(result))
        text = _content_text(result)
        self.assertIn("already_existed", text, f"missing already_existed field: {text}")
        self.assertIn("False", text, f"first add reported already_existed=True: {text}")

    def test_add_point_light_component(self):
        result = _write("add_component", {
            "component_class": "/Script/Engine.PointLightComponent",
            "component_name": "Light",
        })
        self.assertTrue(_is_success(result), _content_text(result))

    def test_add_component_idempotent(self):
        """Second call for the same class must report already_existed=True and not duplicate."""
        r1 = _write("add_component", {
            "component_class": "/Script/Engine.StaticMeshComponent",
            "component_name": "Mesh",
        })
        self.assertTrue(_is_success(r1), _content_text(r1))
        self.assertIn("False", _content_text(r1), "first call should report already_existed=False")

        r2 = _write("add_component", {
            "component_class": "/Script/Engine.StaticMeshComponent",
            "component_name": "Mesh",
        })
        self.assertTrue(_is_success(r2), _content_text(r2))
        self.assertIn("True", _content_text(r2), "second call should report already_existed=True")

    def test_add_component_idempotent_different_desired_name(self):
        """Second call for the same class with a different name still returns the original."""
        _write("add_component", {
            "component_class": "/Script/Engine.PointLightComponent",
            "component_name": "Light1",
        })
        r2 = _write("add_component", {
            "component_class": "/Script/Engine.PointLightComponent",
            "component_name": "Light2",
        })
        self.assertTrue(_is_success(r2), _content_text(r2))
        text = _content_text(r2)
        self.assertIn("True", text, "second call must report already_existed=True")
        self.assertIn("Light1", text, f"second call must return original variable name: {text}")
        self.assertNotIn("Light2", text, f"second call must not have created Light2: {text}")

    def test_create_add_delete_loop_20x(self):
        """Tight regression test for the original Object.h crash.

        Repeats create → add component → compile → save → delete on the same
        path 20 times in one editor session. Pre-fix, this would crash the
        editor within ~5 iterations; post-fix it must complete cleanly.
        """
        _delete_test_bp()
        time.sleep(1)
        for i in range(20):
            r1 = _write("create_bp", {"parent_class": "/Script/Engine.Actor"})
            self.assertTrue(_is_success(r1), f"iteration {i}: create_bp failed — editor may have crashed: {_content_text(r1)}")
            r2 = _write("add_component", {
                "component_class": "/Script/Engine.StaticMeshComponent",
                "component_name": "Mesh",
            })
            self.assertTrue(_is_success(r2), f"iteration {i}: add_component failed: {_content_text(r2)}")
            r3 = _write("compile_and_check")
            self.assertTrue(_is_success(r3), f"iteration {i}: compile_and_check failed: {_content_text(r3)}")
            _delete_test_bp()
            time.sleep(0.5)
        # Re-create for tearDown's _delete_test_bp.
        _write("create_bp", {"parent_class": "/Script/Engine.Actor"})


if __name__ == "__main__":
    unittest.main()
