from app.reviews.diff_locations import added_lines_from_diff


def test_added_lines_exclude_deletions_and_context():
    diff = """diff --git a/example.py b/example.py
--- a/example.py
+++ b/example.py
@@ -3,3 +3,4 @@
 context
-old
+new
+also new
 context
"""
    assert added_lines_from_diff(diff) == {"example.py": frozenset({4, 5})}


def test_multiple_hunks_and_paths_with_spaces():
    diff = """diff --git a/a space.py b/a space.py
--- a/a space.py
+++ b/a space.py
@@ -2 +2 @@
-old
+new
@@ -8,0 +9,2 @@
+one
+two
diff --git a/deleted b/deleted
--- a/deleted
+++ /dev/null
@@ -1 +0,0 @@
-gone
"""
    assert added_lines_from_diff(diff) == {"a space.py": frozenset({2, 9, 10})}


def test_new_content_that_looks_like_file_header_is_still_a_line():
    diff = "diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -0,0 +1,2 @@\n+++ fake-header\n+normal\n"
    assert added_lines_from_diff(diff) == {"x": frozenset({1, 2})}
