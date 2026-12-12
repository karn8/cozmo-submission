"""Track physical shelf compartments and the book stacks inside them."""

from collections import Counter
from dataclasses import dataclass, field
from statistics import median
from uuid import uuid4

MIN_UNTITLED_SPINE_SIZE = 200


@dataclass
class Slot:
    id: str
    frame_ref: str
    part: int
    wide_size: float
    title: str = ""
    match_title: str = ""
    close_reads: int = 0
    retry_after_ms: int | None = None

    @property
    def checked(self) -> bool:
        return self.close_reads >= 2 or bool(self.title and self.close_reads)


@dataclass
class Shelf:
    number: int
    frame_ref: str
    complete_extent: bool
    slots: list[Slot] = field(default_factory=list)
    possible_gaps: dict[tuple, int] = field(default_factory=dict)


@dataclass
class ShelfView:
    shelf: Shelf
    part: int
    axis: int
    visible: list[Slot]
    close_candidates: set[str]
    full_view: bool


@dataclass(frozen=True)
class ShelfInstruction:
    step: tuple
    text: str
    retry_ids: tuple[str, ...] = ()


class ShelfMap:
    def __init__(self):
        self.shelves: list[Shelf] = []
        self.active: Shelf | None = None
        self.by_id: dict[str, Slot] = {}
        self.owner: dict[str, Shelf] = {}
        self.views: list[ShelfView] = []
        self.region_ids: dict[int, int] = {}
        self.pin_frame = False

    def add_slot(self, shelf, part, frame_ref, size):
        slot = Slot(uuid4().hex, frame_ref, part, size)
        self.by_id[slot.id] = slot
        self.owner[slot.id] = shelf
        return slot

    @staticmethod
    def title_matches(shelf, indices, titles):
        stored = Counter(slot.match_title for slot in shelf.slots)
        observed = Counter(titles[i] for i in indices)
        known = {slot.match_title: slot.id for slot in shelf.slots if slot.match_title}
        return {i: known[titles[i]] for i in indices
                if stored[titles[i]] == observed[titles[i]] == 1 and titles[i] in known}

    def place(self, shelf, part, indices, assigned, frame_ref, sizes, close_indices):
        slots = [slot for slot in shelf.slots if slot.part == part]
        positions = {slot.id: i for i, slot in enumerate(slots)}
        pairs = [(i, positions[assigned[index]]) for i, index in enumerate(indices)
                 if assigned.get(index) in positions]
        if len(pairs) < 2:
            return
        order = [position for _, position in pairs]
        if order == sorted(order, reverse=True):
            indices = indices[::-1]
            pairs = [(len(indices) - i - 1, p) for i, p in reversed(pairs)]
        elif order != sorted(order):
            return

        for (start, left), (end, right) in zip(pairs, pairs[1:]):
            between = indices[start + 1:end]
            missing = slots[left + 1:right]
            if len(between) == len(missing):
                for index, slot in zip(between, missing):
                    if slot.id not in assigned.values():
                        assigned.setdefault(index, slot.id)
            elif between and not missing and all(i in close_indices and i not in assigned for i in between):
                # A narrow spine omitted from the wide shot must appear in two
                # close views between the same confirmed neighbors.
                key = (slots[left].id, slots[right].id, len(between))
                shelf.possible_gaps[key] = shelf.possible_gaps.get(key, 0) + 1
                if shelf.possible_gaps[key] == 2:
                    insert_at = shelf.slots.index(slots[right])
                    added = [self.add_slot(shelf, part, frame_ref, 0) for _ in between]
                    shelf.slots[insert_at:insert_at] = added
                    assigned.update((i, slot.id) for i, slot in zip(between, added))

        if not shelf.complete_extent:
            for offsets, before, anchor in (
                (indices[:pairs[0][0]], True, slots[0]) if pairs[0][1] == 0 else ([], True, slots[0]),
                (indices[pairs[-1][0] + 1:], False, slots[-1]) if pairs[-1][1] == len(slots) - 1 else ([], False, slots[-1]),
            ):
                unmatched = [i for i in offsets if i not in assigned]
                if unmatched:
                    insert_at = shelf.slots.index(anchor) + int(not before)
                    added = [self.add_slot(shelf, part, frame_ref, sizes[i]) for i in unmatched]
                    shelf.slots[insert_at:insert_at] = added
                    assigned.update((i, slot.id) for i, slot in zip(unmatched, added))

    def observe(self, regions, assigned, books, titles, frame_ref, sizes, close_indices, aligned_regions, *, elapsed_ms=0):
        self.views = []
        self.region_ids = {}
        self.pin_frame = False
        for region, full_view, groups in regions:
            indices = [i for _, group in groups for i in group]
            matches = Counter(self.owner[assigned[i]].number for i in indices if assigned.get(i) in self.owner)
            number = matches.most_common(1)[0][0] if matches else aligned_regions.get(region)
            shelf = self.shelves[number - 1] if number else None

            if shelf is None:
                for existing in self.shelves:
                    known = self.title_matches(existing, indices, titles)
                    if len(known) >= 2 and not set(known.values()).intersection(assigned.values()):
                        assigned.update(known)
                        shelf = existing
                        break

            initial = shelf is None
            if initial:
                if self.shelves and not full_view:
                    continue
                # Distant spines can hint that there are books in the room,
                # but a new shelf count needs legible text or larger spines.
                if not any(titles[i] for i in indices) and median(sizes[i] for i in indices) < MIN_UNTITLED_SPINE_SIZE:
                    continue
                shelf = Shelf(len(self.shelves) + 1, frame_ref, full_view)
                self.shelves.append(shelf)
                self.pin_frame = True
            self.region_ids[region] = shelf.number
            for axis, group in groups:
                parts = Counter(self.by_id[assigned[i]].part for i in group if self.owner.get(assigned.get(i)) is shelf)
                if parts:
                    part = parts.most_common(1)[0][0]
                    if len(parts) == 1:
                        self.place(shelf, part, group, assigned, frame_ref, sizes, close_indices)
                elif initial or (full_view and not shelf.complete_extent):
                    part = shelf.slots[-1].part + 1 if shelf.slots else 1
                    for index in group:
                        slot = self.add_slot(shelf, part, frame_ref, sizes[index])
                        shelf.slots.append(slot)
                        assigned[index] = slot.id
                else:
                    continue

                visible = []
                close_candidates = set()
                for index in group:
                    key = assigned.get(index)
                    if self.owner.get(key) is not shelf:
                        continue
                    slot = self.by_id[key]
                    if slot.part != part:
                        continue
                    after_retry = slot.retry_after_ms is not None and elapsed_ms > slot.retry_after_ms
                    closer_view = sizes[index] >= max(225, 1.18 * slot.wide_size)
                    if index in close_indices or closer_view:
                        close_candidates.add(slot.id)
                    close = index in close_indices and (after_retry or closer_view)
                    if books[index]["title"] and (not slot.title or (close and not slot.close_reads)):
                        slot.title = books[index]["title"]
                        slot.match_title = titles[index]
                        slot.frame_ref = frame_ref
                    if close and not slot.checked and (slot.title or not slot.close_reads or after_retry):
                        slot.close_reads += 1
                        slot.frame_ref = frame_ref
                    visible.append(slot)
                if visible:
                    self.views.append(ShelfView(shelf, part, axis, visible, close_candidates, full_view))

            if full_view and not shelf.complete_extent and all(slot.id in assigned.values() for slot in shelf.slots):
                shelf.complete_extent = True
                shelf.frame_ref = frame_ref
                self.pin_frame = True
                for index in indices:
                    key = assigned.get(index)
                    if self.owner.get(key) is shelf:
                        self.by_id[key].wide_size = sizes[index]

        if self.active is None and self.shelves:
            self.active = self.shelves[0]

    def request_retry(self, item_ids: tuple[str, ...], elapsed_ms: int) -> None:
        for item_id in item_ids:
            slot = self.by_id[item_id]
            if slot.retry_after_ms is None:
                slot.retry_after_ms = elapsed_ms

    @staticmethod
    def retry_instruction(view: ShelfView, spoken: set[tuple], *, allow_wide: bool = False) -> ShelfInstruction | None:
        targets = [i for i, slot in enumerate(view.visible)
                   if not slot.title and slot.retry_after_ms is None
                   and (allow_wide or slot.close_reads or slot.id in view.close_candidates)]
        if not targets:
            return None
        ids = tuple(view.visible[i].id for i in targets)
        step = (view.shelf.number, "retry_spines", ids[0])
        if step in spoken:
            return None
        if len(targets) == len(view.visible):
            where = "the spine in this view" if len(targets) == 1 else "the spines in this group"
        elif targets == list(range(len(targets))):
            edge = "at the top" if view.axis == 0 else "on the left"
            where = f"the book{'s' if len(targets) > 1 else ''} {edge}"
        elif targets == list(range(len(view.visible) - len(targets), len(view.visible))):
            edge = "at the bottom" if view.axis == 0 else "on the right"
            where = f"the book{'s' if len(targets) > 1 else ''} {edge}"
        elif len(targets) == 1 and 0 < len(view.visible[targets[0] - 1].title) <= 50:
            neighbor = view.visible[targets[0] - 1].title
            side = "below" if view.axis == 0 else "to the right of"
            where = f"the spine {side} {neighbor}"
        else:
            where = "one spine in this group" if len(targets) == 1 else "a few spines in this group"
        return ShelfInstruction(step, f"I couldn't read {where}. Please show that spot again a little closer and hold steady.", ids)

    def next_instruction(self, spoken: set[tuple], has_books: bool) -> ShelfInstruction | None:
        shelf = self.active
        if shelf is None:
            return None

        # The active shelf owns camera guidance until its overview and all
        # of its stacks have been checked, even if another shelf comes into view.
        while (shelf.number, "shelf_covered") in spoken:
            if shelf.number == len(self.shelves):
                return None
            shelf = self.shelves[shelf.number]
            self.active = shelf

        views = [view for view in self.views if view.shelf is shelf]
        if not views:
            step = (shelf.number, "return_to_shelf")
            started = any(key[0] == shelf.number and key[1] in ("show_shelf", "move_closer") for key in spoken)
            if started and has_books and step not in spoken:
                return ShelfInstruction(step, f"Let's finish shelf {shelf.number} first. Show me the last few books from that shelf again.")
            # Follow a clear new shelf after the reminder, leaving any
            # unfinished positions on the earlier shelf open for review.
            new_view = next((view for view in self.views if view.full_view and any(slot.title for slot in view.visible)
                             and (view.shelf.number, "shelf_covered") not in spoken), None)
            if has_books and new_view:
                self.active = shelf = new_view.shelf
                views = [view for view in self.views if view.shelf is shelf]
            else:
                for visible_view in self.views:
                    retry = self.retry_instruction(visible_view, spoken, allow_wide=has_books and step in spoken)
                    if retry:
                        return retry
                return None
        if not shelf.complete_extent:
            step = (shelf.number, "show_shelf")
            if step not in spoken:
                return ShelfInstruction(step, f"Please back up so I can see all of shelf {shelf.number} in one shot.")

        pending = [slot for slot in shelf.slots if not slot.checked]
        if not pending:
            if not shelf.complete_extent:
                return None
            unread = sum(not slot.title for slot in shelf.slots)
            review = f" I marked {unread} {'title' if unread == 1 else 'titles'} for review." if unread else ""
            text = f"Shelf {shelf.number} is covered.{review} You can show me the next shelf, or say you're done."
            return ShelfInstruction((shelf.number, "shelf_covered"), text)

        part = pending[0].part
        view = next((view for view in views if view.part == part), None)
        pending = [slot for slot in pending if slot.part == part]
        if view and (shelf.number, "move_closer", part) in spoken:
            retry = self.retry_instruction(view, spoken, allow_wide=has_books and not view.full_view)
            if retry:
                return retry
        instruction = self.guide_part(shelf, view, pending, spoken)
        if instruction and instruction.step not in spoken:
            return instruction
        for visible_view in views:
            retry = self.retry_instruction(visible_view, spoken)
            if retry:
                return retry
        return None

    @staticmethod
    def guide_part(shelf, view, pending, spoken):
        part = pending[0].part
        prefix = (shelf.number,)
        start = (*prefix, "move_closer", part)
        stack_count = max(slot.part for slot in shelf.slots)
        if start not in spoken:
            if part == 1:
                where = "the first group of books" if stack_count > 1 else "the first few books"
                count = len(shelf.slots)
                text = f"I can see about {count} books on shelf {shelf.number}. Move closer to {where} and hold steady."
            else:
                text = f"Stay on shelf {shelf.number} and move closer to the next group of books."
            return ShelfInstruction(start, text)
        if view is None:
            return ShelfInstruction((*prefix, "return_to_group", part),
                                    f"Stay on shelf {shelf.number} and show the group you were just capturing.")
        order = [slot for slot in shelf.slots if slot.part == part]
        visible = [order.index(slot) for slot in view.visible]
        targets = [order.index(slot) for slot in pending]
        in_view = [i for i in visible if i in targets]
        if in_view:
            if all(order[i].retry_after_ms is not None for i in in_view):
                return None  # Wait for the requested view.
            if not any(slot.close_reads for slot in view.visible):
                return None  # The initial request to move closer is still current.
            group = order[min(in_view) // 6 * 6].id
            return ShelfInstruction((*prefix, "hold_steady", group), "Please hold steady here while I read these spines.")
        first, last = min(visible), max(visible)
        target = min(targets, key=lambda i: max(first - i, i - last, 0))
        if first <= target <= last:
            return ShelfInstruction((*prefix, "show_gap", order[target].id),
                                    "Show me the books between the ones you've just shown, and hold steady.")
        backwards = len(visible) > 1 and visible == sorted(visible, reverse=True)
        toward_start = (target < first) != backwards
        if view.axis == 0:
            direction = "up" if toward_start else "down"
        else:
            direction = "to the left" if toward_start else "to the right"
        return ShelfInstruction((*prefix, "next_group", order[target].id),
                                f"I've recorded this group. Move a little {direction}, keeping the last couple of books in view.")

    def snapshot(self):
        return [
            {"shelf": shelf.number, "frame_ref": shelf.frame_ref, "full_row_visible": shelf.complete_extent,
             "positions": [
                 {"position": index, "item_id": slot.id, "frame_ref": slot.frame_ref, "title": slot.title,
                  "status": ("needs_closeup" if not slot.checked else "identified" if slot.title else "needs_review")}
                 for index, slot in enumerate(shelf.slots, 1)
             ]}
            for shelf in self.shelves
        ]
