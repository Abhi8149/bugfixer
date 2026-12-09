LIBRARY MANAGEMENT EXPECTED BEHAVIOUR

CATALOG AND MEMBERS

1. A book has ISBN, title, author and copies. None of ISBN,
   title or author can be empty. Copies must be a positive integer.
   Adding the same ISBN twice must raise an error.

2. A member has an id and a name; neither can be empty.
   Registering the same member id twice must raise an error.

BORROWING

3. Borrowing needs an existing member and an existing book,
   and at least one available copy. Otherwise it raises an error.

4. A member can hold AT MOST 3 books at a time.
   Example: a member with 3 active loans tries to borrow a 4th
   book -> error, and no copy is taken.

5. A member cannot borrow the same ISBN twice at the same time.

6. A successful borrow reduces available copies by exactly 1
   and records the loan with its borrow day.

FINES

7. Returning on time (days_late 0 or less) costs no fine.
   Otherwise fine = days_late * 2, with a maximum fine of 100.
   Examples:
   - 5 days late -> fine 10.
   - 60 days late -> raw 120, capped to 100.

RETURNING

8. Returning needs an active loan for that member and book,
   otherwise it raises an error.
9. A successful return removes the loan AND makes one copy
   available again.
   Example: available 2 -> borrow -> 1 -> return on time -> 2,
   fine 0.

SEARCH

10. Search matches title or author, CASE-INSENSITIVE, and
    returns matching titles sorted A to Z.
    Example: books "Python Basics" and "Advanced Python" exist.
    Searching "PYTHON" -> ["Advanced Python", "Python Basics"].
    An empty keyword returns an empty list.

MANUAL TEST CASES (executable - used exactly as written)

```python
import pytest
from library_management import Library

def make_library():
    library = Library()
    library.add_book("B1", "Python Basics", "Asha Rao", 2)
    library.add_book("B2", "Advanced Python", "Ravi Menon", 1)
    library.add_book("B3", "Data Science", "Asha Rao", 1)
    library.add_book("B4", "Networks", "Kiran Shah", 1)
    library.register_member("M1", "Neha")
    return library

def test_borrow_limit_is_three():
    library = make_library()
    library.borrow_book("M1", "B1", 1)
    library.borrow_book("M1", "B2", 1)
    library.borrow_book("M1", "B3", 1)
    with pytest.raises(ValueError):
        library.borrow_book("M1", "B4", 1)

def test_return_restores_available_copy():
    library = make_library()
    library.borrow_book("M1", "B1", 1)
    assert library.get_available_copies("B1") == 1
    fine = library.return_book("M1", "B1", return_day=5, due_day=5)
    assert fine == 0
    assert library.get_available_copies("B1") == 2

def test_fine_is_capped_at_100():
    library = make_library()
    assert library.calculate_fine(60) == 100
    assert library.calculate_fine(5) == 10

def test_search_is_case_insensitive_and_sorted():
    library = make_library()
    assert library.search_books("PYTHON") == ["Advanced Python", "Python Basics"]

def test_control_normal_borrow():
    library = make_library()
    library.borrow_book("M1", "B1", 1)
    assert library.get_available_copies("B1") == 1

def test_control_unknown_isbn_rejected():
    library = make_library()
    with pytest.raises(ValueError):
        library.borrow_book("M1", "UNKNOWN", 1)
```
