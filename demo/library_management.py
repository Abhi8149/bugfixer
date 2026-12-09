"""
Library Management System (medium-level demo for BugFixer Lite).

Classes:
- Book: one book title in the catalog (with total/available copies).
- Member: one library member.
- Library: catalog + members + loans, with borrow/return, fine
  calculation and search.

Days are simple integers (day numbers), so behaviour is fully
deterministic. All rules are in the docstrings, with examples.
The examples describe the CORRECT behaviour.
"""


class Book:
    """One book in the catalog."""

    def __init__(self, isbn: str, title: str, author: str, copies: int):
        """
        Rules:
        - ISBN, title and author cannot be empty.
        - Copies must be a positive integer.
        - A new book starts with all copies available.
        """
        if not isbn:
            raise ValueError("ISBN cannot be empty")
        if not title:
            raise ValueError("Title cannot be empty")
        if not author:
            raise ValueError("Author cannot be empty")
        if not isinstance(copies, int) or copies <= 0:
            raise ValueError("Copies must be a positive integer")
        self.isbn = isbn
        self.title = title
        self.author = author
        self.total_copies = copies
        self.available_copies = copies


class Member:
    """One library member. A member can borrow at most 3 books at a time."""

    MAX_BOOKS = 3

    def __init__(self, member_id: str, name: str):
        """
        Rules:
        - Member id and name cannot be empty.
        """
        if not member_id:
            raise ValueError("Member id cannot be empty")
        if not name:
            raise ValueError("Member name cannot be empty")
        self.member_id = member_id
        self.name = name


class Library:
    """Catalog, members and active loans of a small library."""

    FINE_PER_DAY = 2
    FINE_CAP = 100

    def __init__(self):
        self.books = {}    # isbn -> Book
        self.members = {}  # member_id -> Member
        self.loans = {}    # member_id -> {isbn: borrow_day}

    def add_book(self, isbn: str, title: str, author: str, copies: int):
        """
        Add a book to the catalog.
        Adding the same ISBN again must raise ValueError.
        """
        if isbn in self.books:
            raise ValueError("Book with this ISBN already exists")
        self.books[isbn] = Book(isbn, title, author, copies)

    def register_member(self, member_id: str, name: str):
        """
        Register a member.
        Registering the same member id again must raise ValueError.
        """
        if member_id in self.members:
            raise ValueError("Member id already registered")
        self.members[member_id] = Member(member_id, name)
        self.loans[member_id] = {}

    def get_available_copies(self, isbn: str) -> int:
        """
        Copies currently available for an ISBN.
        Unknown ISBN must raise ValueError.
        """
        if isbn not in self.books:
            raise ValueError("Unknown ISBN")
        return self.books[isbn].available_copies

    def borrow_book(self, member_id: str, isbn: str, borrow_day: int):
        """
        Borrow one copy of a book.

        Rules:
        - Member and book must exist (otherwise ValueError).
        - At least one copy must be available.
        - A member can hold AT MOST 3 books at a time. Borrowing a
          4th book must raise ValueError.
        - A member cannot borrow the same ISBN twice at the same time.
        - On success, available copies decrease by 1 and the loan
          is recorded with its borrow day.

        Example: A member with 3 active loans tries to borrow one
        more book -> ValueError, and no copy is taken.
        """
        if member_id not in self.members:
            raise ValueError("Unknown member")
        if isbn not in self.books:
            raise ValueError("Unknown ISBN")
        book = self.books[isbn]
        if book.available_copies <= 0:
            raise ValueError("No copies available")
        if isbn in self.loans[member_id]:
            raise ValueError("Member already has this book")
        if len(self.loans[member_id]) > Member.MAX_BOOKS:
            raise ValueError("Borrow limit reached")

        book.available_copies -= 1
        self.loans[member_id][isbn] = borrow_day

    def calculate_fine(self, days_late: int):
        """
        Fine for returning a book late.

        Rules:
        - days_late 0 or negative means the book was on time: fine 0.
        - Otherwise fine = days_late * 2.
        - The fine can never be more than 100 (the cap).

        Examples:
        - 5 days late -> fine 10.
        - 60 days late -> raw fine 120, capped to 100.
        """
        if days_late <= 0:
            return 0
        return days_late * self.FINE_PER_DAY

    def return_book(self, member_id: str, isbn: str,
                    return_day: int, due_day: int):
        """
        Return a borrowed book and get the fine (0 if on time).

        Rules:
        - The member must actually have this book on loan,
          otherwise ValueError.
        - On return, the loan is removed AND one copy becomes
          available again.
        - Fine is calculated from days_late = return_day - due_day
          using calculate_fine.

        Example: A book is borrowed (available goes 2 -> 1) and
        then returned on time. Available must become 2 again, and
        the fine must be 0.
        """
        if member_id not in self.loans or isbn not in self.loans[member_id]:
            raise ValueError("This book is not on loan to this member")
        del self.loans[member_id][isbn]
        days_late = return_day - due_day
        return self.calculate_fine(days_late)

    def search_books(self, keyword: str):
        """
        Search titles and authors by a keyword.

        Rules:
        - Matching is CASE-INSENSITIVE: searching "python" must
          find a book titled "Python Basics".
        - The keyword may match the title or the author.
        - Return the matching book TITLES sorted in ascending
          (A to Z) order.
        - An empty keyword returns an empty list.

        Example: Books "Python Basics" and "Advanced Python" exist.
        Searching "PYTHON" returns ["Advanced Python", "Python Basics"].
        """
        if not keyword:
            return []
        results = []
        for book in self.books.values():
            if keyword in book.title or keyword in book.author:
                results.append(book.title)
        return sorted(results, reverse=True)
