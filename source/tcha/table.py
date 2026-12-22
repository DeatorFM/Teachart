import bisect
from collections.abc import Iterator
from hmac import new
from itertools import accumulate

from nativeelements.baseelement import (
    BaseElementDefinitions,
    BaseElementDelegate,
    BaseElementEditor,
    BaseElementModel,
    BaseElementToolset,
    BaseTextElementEditor,
)
from PyQt6.QtCore import QT_TR_NOOP as tr
from PyQt6.QtCore import (
    QAbstractItemModel,
    QByteArray,
    QEvent,
    QMimeData,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    QPoint,
    QRect,
    QSize,
    Qt,
    pyqtSignal,
    pyqtSlot,
)
from PyQt6.QtGui import (
    QAction,
    QContextMenuEvent,
    QDrag,
    QDropEvent,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QWheelEvent,
)
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListView,
    QMenu,
    QMessageBox,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableView,
    QWidget,
)
from styling.utils import SvgIcon
from tcha.consts import (
    CellAction,
    ClipboardContent,
    EditingLevel,
    TableViewMode,
)
from tcha.elements import (
    compatible_mime_types,
)
from tcha.error import StandardLogger
from tcha.settings import Settings
from tcha.tablemodel import (
    CellItem,
    CellModel,
    IndexModel,
    TableModel,
    Trindex,
)
from tcha.utils import ClipboardStatus


class CellGeometry:
    """Object that defines the geometry of a cell"""

    def __init__(self, index: QModelIndex):
        self._index = index

        if index.isValid():
            item: CellItem = index.data()
            self._height_range = item.height + 1
            self._positions: tuple[int] = tuple(
                accumulate(model.item_size.height() for model in item)
            )
        else:
            self._height_range = -1
            self._positions = ()

    @property
    def index(self) -> QModelIndex:
        return self._index

    def get_cell_index(self, gcell_top_left: QPoint, gmouse_pos: QPoint) -> int:
        """Returns the index for the mouse position and the top left corner of the cell"""
        ypos = gmouse_pos.y() - gcell_top_left.y()
        if ypos < self._height_range:
            return bisect.bisect_left(self._positions, ypos)

        return -1

    def __str__(self):
        return f"CellGeometry.positions = {self._positions}"


class CellEditorMenu(QMenu):
    def __init__(self, parent=None):
        super().__init__("Cell options", parent)
        self.ac_cut = self.addAction(self.tr("Cut element"))
        self.ac_copy = self.addAction(SvgIcon(":/common/copy"), self.tr("Copy element"))
        self.ac_paste = self.addAction(SvgIcon(":/common/paste"), self.tr("Paste element"))
        self.ac_paste.setEnabled(False)
        self.addSeparator()
        self.ac_mov_up = self.addAction(SvgIcon(":/common/move_up"), self.tr("Move element up"))
        self.ac_mov_dwn = self.addAction(
            SvgIcon(":/common/move_down"), self.tr("Move element down")
        )
        self.ac_remove_element = self.addAction(
            self.style().standardIcon(QStyle.StandardPixmap.SP_TrashIcon), self.tr("Remove element")
        )

    def exec(self, pos=QPoint, paste_enabled: bool = False, i0: bool = False, ilast: bool = False):
        self.ac_paste.setEnabled(paste_enabled)
        self.ac_mov_up.setEnabled(not i0)
        self.ac_mov_dwn.setEnabled(not ilast)
        return super().exec(pos, None)


class CellEditor(QListView):
    geometriesChanged = pyqtSignal()
    elementActivated = pyqtSignal(bool)
    currentIndexChanged = pyqtSignal(QModelIndex, QModelIndex)

    def __init__(self, parent: QWidget | None = None) -> None:
        """Used to edit a cell model"""
        super().__init__(parent)
        self._toolsets: dict[str, BaseElementToolset] | None = None

        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFrameShape(QListView.Shape.NoFrame)
        self.setLineWidth(0)
        self.setSizeAdjustPolicy(QListView.SizeAdjustPolicy.AdjustToContents)
        self.setSelectionMode(QListView.SelectionMode.SingleSelection)
        self.setSelectionBehavior(QListView.SelectionBehavior.SelectRows)
        self.setEditTriggers(QListView.EditTrigger.CurrentChanged)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAutoFillBackground(True)

        self.setDragEnabled(True)
        self.setDragDropMode(QListView.DragDropMode.DragDrop)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)

        self.menu = CellEditorMenu(self)

        self._editor_just_destroyed = False
        self._drag_start_position: QPoint | None = None
        self._pres_mode = False

    # Toolset methods

    def set_toolset_reference(self, toolsets: dict[str, BaseElementToolset]) -> None:
        """Sets the toolsets that needs to be used by the element editors"""
        self._toolsets = toolsets

    def on_closed(self) -> None:
        self.setCurrentIndex(QModelIndex())

    def model(self) -> CellModel:
        return super().model()

    @property
    def editor(self) -> BaseElementEditor | BaseTextElementEditor | None:
        """Returns the currently opened editor if existing else None"""
        return self.indexWidget(self.currentIndex())

    def setModel(self, model):
        super().setModel(model)
        self.setCurrentIndex(QModelIndex())
        model.rowsInserted.connect(self.update_list_geometry)
        model.rowsRemoved.connect(self.update_list_geometry)

    def update_list_geometry(self, index: QModelIndex()) -> None:  # type: ignore
        self.geometriesChanged.emit()
        self.scheduleDelayedItemsLayout()

    def wheelEvent(self, e):
        e.ignore()
        return super().wheelEvent(e)

    def close_active_editor(self, submit=True) -> None:
        if self.editor:
            if submit:
                self.commitData(self.editor)
            else:
                self.model().revert_work_data(self.currentIndex())
            self.closeEditor(self.editor)

    def closeEditor(
        self,
        editor: BaseElementEditor | BaseTextElementEditor,
        hint=QStyledItemDelegate.EndEditHint.NoHint,
    ) -> None:

        if editor:
            if hint == QStyledItemDelegate.EndEditHint.RevertModelCache:
                self.model().revert_work_data(self.currentIndex())
            super().closeEditor(editor, hint)
            self._editor_just_destroyed = True
            self.setCurrentIndex(QModelIndex())
            self.setFocus()
            self.elementActivated.emit(False)
            StandardLogger.debug(
                f"An element editor has been closed: {editor}, {hint.name}",
                extra={"sender": "CELLEDITOR"},
            )

    def remove_current_element(self) -> None:
        """Removes element of current index"""
        result = QMessageBox.question(
            None,
            tr("Confirm removal"),
            tr("Are you sure you want to permanently remove the selected element?"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if result == QMessageBox.StandardButton.Yes:
            model = self.model()
            index = self.currentIndex()
            self.setCurrentIndex(QModelIndex())
            model.removeRow(index.row())

    def move_element_up(self, index=QModelIndex()) -> None:  # noqa: B008
        """Move element with active editor up by one"""
        model = self.model()
        idx = index if index.isValid() else self.currentIndex()
        if idx.row() > 0:
            model.moveRow(QModelIndex(), idx.row(), QModelIndex(), idx.row() - 1)

    def move_element_down(self, index=QModelIndex()) -> None:  # noqa: B008
        """Move element with active editor down by one"""
        model = self.model()
        idx = index if index.isValid() else self.currentIndex()
        if idx.row() != model.rowCount() - 1:
            model.moveRow(QModelIndex(), idx.row(), QModelIndex(), idx.row() + 1)

    def clear_item(self) -> None:
        """Removes all objects from the current CellItem"""
        result = QMessageBox.question(
            None,
            "Confirm deletion",
            "Are you sure to permanently delete the entire cell's content?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if result == QMessageBox.StandardButton.Yes:
            self.model().clear()

    def can_make_element_from_mime_data(self) -> bool:
        current = frozenset(QApplication.clipboard().mimeData().formats())
        compatible = compatible_mime_types()
        return current <= compatible

    def currentChanged(self, current: QModelIndex, previous: QModelIndex):
        super().currentChanged(current, previous)
        self.currentIndexChanged.emit(current, previous)
        self.elementActivated.emit(True)

    def paintEvent(self, e: QPaintEvent | None) -> None:
        self.scrollToTop()
        super().paintEvent(e)
        if self._editor_just_destroyed:
            self._editor_just_destroyed = False
            self.geometriesChanged.emit()

    def copy_index(self, index: QModelIndex) -> None:
        if index.isValid():
            clipboard = QApplication.clipboard()
            mime_data = self.model().mimeData([index], Qt.DropAction.CopyAction)
            clipboard.setMimeData(mime_data)

    def paste_index(self, index: QModelIndex) -> None:
        if index.isValid():
            clipboard = QApplication.clipboard()
            mime_data = clipboard.mimeData()
            self.model().dropMimeData(mime_data, Qt.DropAction.CopyAction, index.row(), 0, index)

    def copy_current_index(self) -> None:
        if (
            self.editor and self.editor.can_copy()
        ):  # Copy permission check to avoid overwriting copied data of active editor
            self.copy_index(self.currentIndex())

    def enable_presenter_mode(self, enabled: bool):
        self._pres_mode = enabled
        current = self.currentIndex()
        self.change_index(current)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_start_position = event.pos()
            index = self.indexAt(event.pos())
            if self.state() == QListView.State.EditingState and index != self.currentIndex():
                self.close_active_editor()
                if index.isValid():
                    self.setCurrentIndex(index)
                    self.edit(index)
                event.accept()
                return
        super().mousePressEvent(event)

    def change_index(self, new_idx: QModelIndex) -> None:
        self.setCurrentIndex(QModelIndex())
        if new_idx.isValid():
            self.setCurrentIndex(new_idx)

    def go_index_by(self, by_row: int) -> None:
        row_index = self.currentIndex().row()

        row_index += by_row

        new_index = self.model().index(row_index, 0)

        if new_index.isValid():
            self.close_active_editor()
            self.edit(new_index)
            self.setCurrentIndex(new_index)

    def mouseMoveEvent(self, event):
        if not (event.buttons() & Qt.MouseButton.LeftButton):
            return

        if not self._drag_start_position:
            return

        if (
            event.pos() - self._drag_start_position
        ).manhattanLength() < QApplication.startDragDistance():
            return

        drag = QDrag(self)
        mime_data = self.model().mimeData([self.currentIndex()], Qt.DropAction.MoveAction)
        drag.setMimeData(mime_data)
        drag.exec(Qt.DropAction.MoveAction)

    def keyPressEvent(self, ev: QKeyEvent):
        if ev.modifiers() == Qt.KeyboardModifier.AltModifier:
            match ev.key():
                case Qt.Key.Key_Up:
                    self.go_index_by(-1)
                    ev.accept()
                    return
                case Qt.Key.Key_Down:
                    self.go_index_by(1)
                    ev.accept()
                    return
                case _:
                    ev.accept()
                    return
        ev.ignore()
        return
        # return super().keyPressEvent(ev)

    def dropEvent(self, event: QDropEvent):
        if event.source() == self:
            event.setDropAction(Qt.DropAction.MoveAction)
            event.accept()

            drop_index = self.indexAt(event.position().toPoint())
            drop_row = drop_index.row() if drop_index.isValid() else self.model().rowCount()

            self.model().dropMimeData(
                event.mimeData(), event.dropAction(), drop_row, 0, QModelIndex()
            )
        else:
            event.ignore()

    def contextMenuEvent(self, ev: QContextMenuEvent):
        index = self.indexAt(ev.pos())
        if index.isValid():
            action = self.menu.exec(
                ev.globalPos(),
                ClipboardStatus.content_type() == ClipboardContent.CopiedIndex,
                index.row() == 0,
                index.row() == self.model().rowCount() - 1,
            )

            match action:
                case self.menu.ac_copy:
                    self.copy_index(index)
                case self.menu.ac_paste:
                    self.paste_index(index)
                case self.menu.ac_mov_up:
                    self.move_element_up(index)
                case self.menu.ac_mov_dwn:
                    self.move_element_down(index)
                case self.menu.ac_remove_element:
                    self.model().removeRow(index.row())

            self.close_active_editor()

            ev.accept()

    def itemDelegateForIndex(self, index: QModelIndex) -> QStyledItemDelegate | None:
        model = index.data()
        if isinstance(model, BaseElementModel) and self._toolsets:
            toolset = self._toolsets[model.name]
            delegate = model.delegate(toolset, self)
            delegate.commitData.connect(self.commitData)
            delegate.closeEditor.connect(self.closeEditor)
            delegate.sizeHintChanged.connect(self.update_list_geometry)
            delegate.pres_mode = self._pres_mode

            return delegate
        else:
            return None

    def sizeHint(self) -> QSize:
        return self.model().sizeHint(self.width())


class CellDelegate(QStyledItemDelegate):
    editorOpened = pyqtSignal(QListView)

    def __init__(self, parent: QObject | None = ...) -> None:
        super().__init__(parent)
        self._delegates = {}
        self._open_editor_index = QModelIndex()

        self.hovered_index = Trindex(QModelIndex(), -1)
        self.extra_emit = False

        self.element_selection = False
        self.mouse_pos = QPoint()

    def set_delegates(self, delegates: dict[str, BaseElementDelegate]):
        self._delegates = delegates

    def paint(
        self, painter: QPainter | None, option: QStyleOptionViewItem, index: QModelIndex
    ) -> None:
        if not self.hovered_index:
            painter.save()
            super().paint(painter, option, QModelIndex())
            painter.restore()

        if index != self._open_editor_index:
            # Apply 2px padding to simulate CellEditor frame
            cell_rect = option.rect.adjusted(2, 2, -2, -2)
            y_offset = 2

            cell: CellItem[BaseElementModel] = index.data()
            sub_option = QStyleOptionViewItem(option)
            if cell:
                cmodel = CellModel(cell, index)
                for i, model in enumerate(cell):
                    if model:
                        delegate: BaseElementDelegate = self._delegates.get(model.name)
                        delegate_size = delegate.sizeHint(sub_option, cmodel.index(i, 0))
                        sub_option.rect = QRect(
                            QPoint(cell_rect.x(), cell_rect.y() + y_offset),
                            delegate_size,
                        )
                        if self.hovered_index.lies_on(index, i):
                            painter.save()
                            super().paint(painter, sub_option, QModelIndex())
                            painter.restore()
                        else:
                            pass
                        delegate.paint(painter, sub_option, cmodel.index(i, 0), False)
                        y_offset += delegate_size.height()

            if self.extra_emit:
                self.sizeHintChanged.emit(index)
                self.extra_emit = False

    def createEditor(
        self, parent: QWidget | None, option: QStyleOptionViewItem, index: QModelIndex
    ) -> QWidget | None:
        self._editor = CellEditor(parent)
        self._editor.geometriesChanged.connect(
            lambda: self.update_cell_geometry(option.rect, index)
        )
        self._editor.setFocus()
        self._open_editor_index = QPersistentModelIndex(index)
        return self._editor

    def updateEditorGeometry(
        self, editor: QWidget | None, option: QStyleOptionViewItem, index: QModelIndex
    ) -> None:
        editor_rect = option.rect.adjusted(2, 2, -2, -2)
        if editor.geometry() != editor_rect:
            editor.setGeometry(editor_rect)
            editor.viewport().update()

    def setEditorData(self, editor: CellEditor | None, index: QModelIndex) -> None:
        if editor:
            model: CellItem = index.data(Qt.ItemDataRole.EditRole)
            editor.setModel(model)
            self.editorOpened.emit(editor)

            if self.hovered_index.table_index == index:
                selected = model.index(self.hovered_index.cell_index, 0)
                editor.setCurrentIndex(selected)
                editor.edit(selected)
                return

    def setModelData(self, editor: CellEditor, model: TableModel, index: QModelIndex):
        model.setData(index, editor.model().item)

    def update_cell_geometry(self, rect: QRect, index: QModelIndex) -> None:
        self.sizeHintChanged.emit(index)

    def eventFilter(self, object: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.FocusOut:
            return True

        if (  # noqa: SIM102
            event.type() == QEvent.Type.KeyPress
            and isinstance(event, QKeyEvent)
            and isinstance(object, CellEditor)
        ):  # noqa: RUF100, SIM102
            if object.state() == QListView.State.EditingState:
                object.keyPressEvent(event)
                return True

        return super().eventFilter(object, event)

    def destroyEditor(self, editor: CellEditor, index: QModelIndex):
        self._open_editor_index = QModelIndex()
        super().destroyEditor(editor, index)

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        if index.isValid():
            return index.data(Qt.ItemDataRole.SizeHintRole)
        return QSize(0, 0)


class HeaderView(QHeaderView):
    editingStarted = pyqtSignal()

    def __init__(self, orientation: Qt.Orientation, parent: QWidget | None = ...) -> None:
        super().__init__(orientation, parent)
        self.line_edit = QLineEdit(self)
        self._last_section = 0
        self._state = QByteArray()

        self.setSectionsClickable(True)
        self.setHighlightSections(True)
        self.setStretchLastSection(False)
        self.setSectionsMovable(True)
        self.line_edit.hide()

        self.line_edit.editingFinished.connect(self.on_editing_finished)
        self.sectionDoubleClicked.connect(self.activate_editor)
        self.sectionPressed.connect(self.remember)
        self.sectionResized.connect(self.on_section_resized)

        if orientation == Qt.Orientation.Horizontal:
            self.setFixedHeight(30)
            self.setMinimumSectionSize(100)
        else:
            self.setFixedWidth(30)
            self.setMinimumSectionSize(30)

    def model(self) -> TableModel:
        return super().model()

    def activate_editor(self, section: int) -> None:
        """Activates the QLineEdit editor to edit the label of a section"""
        if self.orientation() == Qt.Orientation.Horizontal:
            self.editingStarted.emit()
            text = self.model().headerData(
                self.visualIndex(section),
                self.orientation(),
                Qt.ItemDataRole.DisplayRole,
            )
            self.line_edit.setText(str(text))
            self.line_edit.show()
            self._last_section = self.visualIndex(section)
            rect = self.rect()
            pos = self.sectionPosition(section)
            self.line_edit.setGeometry(
                rect.x() + pos, rect.y(), self.sectionSize(section), rect.height()
            )

    def on_section_resized(self, logicalIndex: int, oldSize: int, newSize: int) -> None:
        # CHANGED TO LOGICAL INDEX

        if self.orientation() == Qt.Orientation.Horizontal:
            cells: list[CellItem] = self.model().get_column(logicalIndex)
            self.model().setHeaderData(
                logicalIndex,
                self.orientation(),
                QSize(newSize, 30),
                Qt.ItemDataRole.SizeHintRole,
            )
            # Recalculate every item based on
            for cell in cells:
                cell.recalculate_items()

    def on_editing_finished(self) -> None:
        text = self.line_edit.text()
        self.model().setHeaderData(
            self._last_section, self.orientation(), text, Qt.ItemDataRole.DisplayRole
        )
        self.line_edit.hide()

    def remember(self) -> None:
        self._state = self.saveState()


class BaseTable(QTableView):
    changeMade = pyqtSignal()
    editingLevelChanged = pyqtSignal(EditingLevel)
    currentEditorIndexChanged = pyqtSignal(QModelIndex)
    clipboardChanged = pyqtSignal(ClipboardContent)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._painting = True
        self._editor: CellEditor | None = None
        self._drag_start_position: QPoint | None = None
        self._visible_row = -1
        self._toolset_reference: dict[str, BaseElementDefinitions] | None = None
        self._element_selection = Settings.value("User/editor.single_selection")
        self._entered_cell = CellGeometry(QModelIndex())

        self.setEditTriggers(QTableView.EditTrigger.CurrentChanged)
        self.setDragEnabled(True)
        self.setDragDropMode(QTableView.DragDropMode.DragDrop)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setCornerButtonEnabled(False)
        self.setMouseTracking(True)

        self.entered.connect(self._on_entered)

        self.setVerticalScrollMode(QTableView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollMode(QTableView.ScrollMode.ScrollPerPixel)
        self.verticalScrollBar().setSingleStep(10)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSelectionMode(QTableView.SelectionMode.SingleSelection)
        self.setSelectionBehavior(QTableView.SelectionBehavior.SelectItems)

        self.setItemDelegate(CellDelegate(self))
        self.itemDelegate().sizeHintChanged.connect(self.update_row_geometries)
        self.itemDelegate().editorOpened.connect(self.on_editor_opened)

        self.setHorizontalHeader(HeaderView(Qt.Orientation.Horizontal, self))
        self.setVerticalHeader(HeaderView(Qt.Orientation.Vertical, self))

        self.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.verticalHeader().sectionMoved.connect(self.close_active_editor)
        self.verticalHeader().sectionMoved.connect(self._on_vsection_moved)
        self.horizontalHeader().sectionResized.connect(self.close_active_editor)
        self.horizontalHeader().editingStarted.connect(self.close_active_editor)
        self.horizontalHeader().sectionMoved.connect(self._on_hsection_moved)

        self.count_label = QLabel()

    @property
    def editor(self) -> CellEditor | None:
        return self._editor

    def enable_painting(self, painting: bool) -> None:
        self._painting = painting

    def current_model(self) -> BaseElementModel | None:
        """Return model of editor's current index"""
        if self.editor:
            return self.editor.currentIndex().data()
        return None

    # States

    def editing_level(self) -> EditingLevel:
        if self.editor:
            if self.editor.state() == QListView.State.EditingState:
                return EditingLevel.CellEditing | EditingLevel.ElementEditing
            return EditingLevel.CellEditing
        return EditingLevel.NoEditing

    # Model connection and signal handling

    def model(self) -> TableModel:
        return super().model()

    def itemDelegate(self) -> CellDelegate:
        return super().itemDelegate()

    def setModel(self, model: QAbstractItemModel | None) -> bool:
        if model:
            super().setModel(model)
            self.setCurrentIndex(QModelIndex())

            self.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)

            self.model().dataChanged.connect(self.set_extra_emit)
            self.model().dataChanged.connect(self.update_row_geometries)
            self.model().modelChanged.connect(self.on_model_changed)
            self.model().columnsMoved.connect(self.update_row_geometries)
            self.model().rowsMoved.connect(self.update_row_geometries)
            self.model().rowsInserted.connect(self.update_count_label)
            self.model().rowsRemoved.connect(self.update_count_label)
            self.model().rowsRemoved.connect(self._on_row_removed)
            self.model().columnsInserted.connect(self.update_count_label)
            self.model().columnsRemoved.connect(self.update_count_label)
            self.model().columnsRemoved.connect(self._on_column_removed)

            for column in range(self.model().columnCount()):
                size = (
                    self.model()
                    .headerData(column, Qt.Orientation.Horizontal, Qt.ItemDataRole.SizeHintRole)
                    .width()
                )
                self.horizontalHeader().resizeSection(column, size)

            self.update_row_geometries(QModelIndex())
            self.update_count_label()

            return True

        return False

    # Signal Handler

    def on_model_changed(self) -> None:
        self.changeMade.emit()

    def _on_entered(self, index: QModelIndex) -> None:
        self._entered_cell = CellGeometry(index)

    def _on_row_removed(self, parent: QModelIndex, first: int, last: int) -> None:
        for row in range(first, self.model().rowCount()):
            self.model().setHeaderData(
                row,
                Qt.Orientation.Vertical,
                self.verticalHeader().visualIndex(row),
                Qt.ItemDataRole.EditRole,
            )

    def _on_column_removed(self, parent: QModelIndex, first: int, last: int) -> None:
        for col in range(first, self.model().columnCount()):
            self.model().setHeaderData(
                col,
                Qt.Orientation.Horizontal,
                self.verticalHeader().visualIndex(col),
                Qt.ItemDataRole.EditRole,
            )

    def _on_hsection_moved(self, logicalIndex: int, oldVisualIndex: int, newVisualIndex: int):
        StandardLogger.debug(
            f"H-Section moved from {oldVisualIndex} to {newVisualIndex}",
            extra={"sender": "BASETABLE"},
        )
        starting_index = min(oldVisualIndex, newVisualIndex)
        for visual_index in range(starting_index, self.model().columnCount()):
            self.model().setHeaderData(
                self.horizontalHeader().logicalIndex(visual_index),
                Qt.Orientation.Horizontal,
                visual_index,
                Qt.ItemDataRole.EditRole,
            )

    def _on_vsection_moved(self, logicalIndex: int, oldVisualIndex: int, newVisualIndex: int):
        StandardLogger.debug(
            f"V-Section moved from {oldVisualIndex} to {newVisualIndex}",
            extra={"sender": "BASETABLE"},
        )
        starting_index = min(oldVisualIndex, newVisualIndex)
        for visual_index in range(starting_index, self.model().rowCount()):
            self.model().setHeaderData(
                self.verticalHeader().logicalIndex(visual_index),
                Qt.Orientation.Vertical,
                visual_index,
                Qt.ItemDataRole.EditRole,
            )

    # Editor interaction

    @pyqtSlot(QAction)
    def handle_cell_action(self, action: QAction) -> None:
        if self.editor:
            match action.data():
                case CellAction.Discard:
                    self.editor.close_active_editor(False)
                    return
                case CellAction.Accept:
                    self.editor.close_active_editor()
                    return
                case CellAction.RemoveElement:
                    self.editor.remove_current_element()
                    return
                case CellAction.MoveUp:
                    self.editor.move_element_up()
                    return
                case CellAction.MoveDown:
                    self.editor.move_element_down()
                    return
                case CellAction.Clear:
                    self.editor.clear_item()
                    return

    @pyqtSlot(QAction)
    def handle_element_action(self, action: QAction) -> None:
        if self.editor and action.property("is_element_action"):
            model = self.editor.model()
            model.create_model(action.data())

    def add_clipboard_data(self) -> None:
        if self.editor and ClipboardStatus.content_type() == ClipboardContent.ElementData:
            self.editor.model().create_from_clipboard(ClipboardStatus.element_definition())

    def add_column_after_current(self) -> None:
        current = self.currentIndex()
        if current.isValid():
            logical_current = current.column()
            visual_current = self.horizontalHeader().visualIndex(logical_current)

            new_logical = self.model().columnCount()
            self.model().insertColumn(new_logical)

            self.horizontalHeader().moveSection(new_logical, visual_current + 1)
            self.setCurrentIndex(current)

    def add_column_at_end(self) -> None:
        new_logical = self.model().columnCount()
        self.model().insertColumn(new_logical)

    def add_row_after_current(self) -> None:
        current = self.currentIndex()
        if current.isValid():
            logical_current = current.row()
            visual_current = self.verticalHeader().visualIndex(logical_current)

            new_logical = self.model().rowCount()
            self.model().insertRow(new_logical)

            self.verticalHeader().moveSection(new_logical, visual_current + 1)
            self.setCurrentIndex(current)

    def add_row_at_end(self) -> None:
        new_logical = self.model().rowCount()
        self.model().insertRow(new_logical)

    # DELETE
    def add_element(self, element: BaseElementModel) -> None:
        if self.currentIndex().isValid():
            cell = self.currentIndex().data()
            cell.append(element)
            self.model().dataChanged.emit(self.currentIndex(), self.currentIndex())

    def set_extra_emit(self):
        self.itemDelegate().extra_emit = True

    def paintEvent(self, e):
        if self._painting:
            self.verticalHeader().resizeSections()
            super().paintEvent(e)

    def update_row_geometries(self, index: QModelIndex = QModelIndex()) -> None:  # noqa: B008
        if index.isValid():
            self.verticalHeader().resizeSection(index.row(), self.sizeHintForRow(index.row()))
        self.update(index)

    def update_count_label(self) -> None:
        translated1 = tr("R")
        translated2 = tr("C")
        self.count_label.setText(
            f"{translated1} {self.model().rowCount()} | {translated2} {self.model().columnCount()}"
        )

    def cache_editor(self, editor: CellEditor) -> None:
        self._editor = editor

    @pyqtSlot(CellEditor)
    def on_editor_opened(self, editor: CellEditor) -> None:
        """Connects the cell editor with the signals to notify the editor tab"""
        StandardLogger.debug(
            f"Editor opened '{editor}' at {self.currentIndex().row()}|{self.currentIndex().column()}",
            extra={"sender": "TABLE"},
        )
        if isinstance(editor, CellEditor):
            print("Connecting cell editor")
            self.cache_editor(editor)
            self._editor.set_toolset_reference(self._toolset_reference)
            self._editor.selectionModel().currentChanged.connect(
                self.currentEditorIndexChanged.emit
            )
            self._editor.elementActivated.connect(self._on_element_activated)
            self.editingLevelChanged.emit(self.editing_level())
            if self._editor.model():
                self._editor.model().modelChanged.connect(self.changeMade.emit)
                self._editor.model().dataChanged.connect(self.changeMade.emit)

    def _on_element_activated(self, activated: bool) -> None:
        print("Element activated")
        self.editingLevelChanged.emit(
            EditingLevel.ElementEditing | EditingLevel.CellEditing
            if activated
            else EditingLevel.CellEditing
        )

    def set_toolset_reference(self, toolsets: dict[str, BaseElementToolset]) -> None:
        if not self._toolset_reference:
            self._toolset_reference = toolsets

    def close_active_editor(self, hint=QStyledItemDelegate.EndEditHint.NoHint) -> None:
        if self.editor and self.editor.state() == QListView.State.EditingState:
            self.editor.close_active_editor()
        if self.selectionModel():
            self.selectionModel().clearCurrentIndex()
        if self.editor:
            # self.editor.disconnect()
            self.closeEditor(self.editor, hint)

    def closeEditor(self, editor: CellEditor | None, hint: QStyledItemDelegate.EndEditHint) -> None:
        super().closeEditor(editor, hint)
        StandardLogger.debug(
            f"An cell editor has been closed: {editor}, {hint}", extra={"sender": "TABLE"}
        )
        self.verticalHeader().resizeSections()
        self._editor = None
        self.model().clear_cache()
        self.setCurrentIndex(QModelIndex())
        self.editingLevelChanged.emit(EditingLevel.NoEditing)

    # Event handler

    def keyReleaseEvent(self, ev: QKeyEvent):
        if ev.keyCombination().keyboardModifiers() & Qt.KeyboardModifier.ControlModifier:
            updated_index = self.itemDelegate().hovered_index.table_index
            self.itemDelegate().hovered_index = Trindex(QModelIndex(), -1)
            self.update(updated_index)

        super().keyReleaseEvent(ev)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if event.buttons() & Qt.MouseButton.LeftButton:  # noqa: SIM102
            if self._drag_start_position:
                distance = (event.pos() - self._drag_start_position).manhattanLength()
                if distance >= QApplication.startDragDistance():
                    drag = QDrag(self)
                    mime_data = self.model().mimeData(
                        [self.currentIndex()], Qt.DropAction.MoveAction
                    )
                    drag.setMimeData(mime_data)
                    drag.exec(Qt.DropAction.MoveAction)
                    self.close_active_editor()

        if bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier) ^ Settings.value(
            "User/editor.single_selection"
        ):  # CHANGED b.104
            index = self.indexAt(event.pos())
            cell_rect = self.visualRect(index)
            cell_idx = self._entered_cell.get_cell_index(cell_rect.topLeft(), event.pos())
            trindex = Trindex(index, cell_idx)
            if trindex != self.itemDelegate().hovered_index:
                self.itemDelegate().hovered_index = trindex
                self.update(index)

        else:
            self.itemDelegate().hovered_index = Trindex(QModelIndex(), -1)

        super().mouseMoveEvent(event)

    def mousePressEvent(self, e: QMouseEvent) -> None:
        index = self.indexAt(e.pos())
        if e.button() == Qt.MouseButton.LeftButton and self.underMouse():
            self._drag_start_position = e.pos()
            if self.editor:
                self.close_active_editor()
                self.setCurrentIndex(index)
                self.edit(index)
                e.accept()
                return
        elif e.button() == Qt.MouseButton.RightButton:
            self.setCurrentIndex(index)
        #     self.selectionModel().select(index, QItemSelectionModel.SelectionFlag.Select)
        #     e.accept()
        #     return
        super().mousePressEvent(e)

    def dropEvent(self, event: QDropEvent):
        drop_index = self.indexAt(event.position().toPoint())

        # Check if the item is dropped on the active editor
        if self._editor:
            editor_index = self.currentIndex()
            editor_rect = self._editor.mapToGlobal(self._editor.rect().topLeft())
            editor_rect = QRect(editor_rect, self._editor.size())
            drop_position = self.mapToGlobal(event.position().toPoint())

            if editor_rect.contains(drop_position) and drop_index == editor_index:
                drop_pos_local = self._editor.mapFromGlobal(drop_position)
                editor_event = QDropEvent(
                    drop_pos_local.toPointF(),
                    event.dropAction(),
                    event.mimeData(),
                    event.buttons(),
                    event.modifiers(),
                )
                self._editor.dropEvent(editor_event)
                event.accept()
                self.close_active_editor()
                return

            if drop_index.isValid():
                self.close_active_editor()

        # Item is dropped on a different index
        if drop_index.isValid():
            self.close_active_editor()
            success = self.model().dropMimeData(
                event.mimeData(),
                event.dropAction(),
                drop_index.row(),
                drop_index.column(),
                drop_index,
            )
            if success:
                event.accept()
                self.changeMade.emit()
                self.update_row_geometries(drop_index)
                self.scrollTo(drop_index)
            else:
                event.ignore()
        else:
            event.ignore()

        self.close_active_editor()

    # Copy and paste functions

    def can_copy(self) -> bool:
        return self.currentIndex().isValid()

    def copy_index(self, index: QModelIndex) -> None:
        if index.isValid():  # noqa: SIM102
            if self.editor and self.editor.state() == QListView.State.EditingState:
                element_index = self.editor.currentIndex()
                if element_index.isValid():
                    # Copy the individual element
                    self.editor.copy_index(element_index)
                    return

        clipboard = QApplication.clipboard()
        mime_data = self.model().mimeData([index], Qt.DropAction.CopyAction)
        clipboard.setMimeData(mime_data)
        StandardLogger.debug(
            f"Copied entire cell at {index.row()}|{index.column()}", extra={"sender": "TABLE"}
        )

    def copy_current_index(self) -> None:
        if self.editing_level() & EditingLevel.ElementEditing:
            self.editor.copy_current_index()
        elif self.editing_level() & EditingLevel.CellEditing:
            self.copy_index(self.currentIndex())

    def paste_index(self, mime_data: QMimeData) -> None:
        if mime_data and not set(mime_data.formats()).isdisjoint(set(self.model().mimeTypes())):
            current = self.currentIndex()
            self.setCurrentIndex(QModelIndex())
            if current.isValid():
                self.model().dropMimeData(
                    mime_data,
                    Qt.DropAction.CopyAction,
                    current.row(),
                    current.column(),
                    current,
                )


class Table(BaseTable):
    sizesSplitted = pyqtSignal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._top_idx = QModelIndex()
        self._view_mode = TableViewMode.Table
        self._pres_mode = False
        self._can_close_editor = True
        self._exclusive_row = -1

        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)

        self.verticalScrollBar().valueChanged.connect(self.on_vscrolled)
        self.verticalScrollBar().rangeChanged.connect(self.on_vslider_range_changed)

        self.horizontalScrollBar().valueChanged.connect(self.on_hscrolled)
        self.horizontalScrollBar().rangeChanged.connect(self.on_hslider_range_changed)

        self.setContextMenuPolicy(Qt.ContextMenuPolicy.DefaultContextMenu)

        # Linked Widgets

        self.row_list = QComboBox()
        self.row_list.activated.connect(
            lambda row: self.scroll_to_index(self.verticalHeader().logicalIndex(row), -1)
        )

        self.frozen_table = FrozenRowTable(self)

        self.frozen_table.changeMade.connect(self.changeMade.emit)
        self.frozen_table.horizontalHeader().sectionResized.connect(self.close_active_editor)
        self.frozen_table.unfrozen.connect(self.unfreeze_row)
        self.frozen_table.editingLevelChanged.connect(self.editingLevelChanged.emit)

        self.horizontalScrollBar().valueChanged.connect(
            self.frozen_table.horizontalScrollBar().setValue
        )
        self.verticalHeader().sectionMoved.connect(
            lambda x, y, z: self.frozen_table.verticalHeader().moveSection(y, z)
        )

        self.menu = TableMenu(self)
        self.menu.ac_copy_cell.triggered.connect(self.copy_current_index)
        self.menu.ac_paste_cell.triggered.connect(
            lambda: self.paste_index(QApplication.clipboard().mimeData())
        )
        # self.menu.menu_element.triggered.connect(self.handle_element_action)
        self.menu.ac_insert_row.triggered.connect(self.add_row_after_current)
        self.menu.ac_insert_column.triggered.connect(self.add_column_after_current)
        self.menu.ac_remove_row.triggered.connect(self.remove_current_row)
        self.menu.ac_remove_column.triggered.connect(self.remove_current_column)
        self.menu.ac_freeze_row.triggered.connect(self.freeze_current_row)

    # Model setter / getter

    def model(self) -> TableModel:
        return super().model()

    def setModel(self, model: QAbstractItemModel | None) -> bool:
        result = super().setModel(model)
        if result:
            model.rowsAboutToBeRemoved.connect(self._on_rows_about_to_be_removed)
            model.rowsInserted.connect(self._on_rows_inserted)
            self.on_vscrolled()
            self.on_hscrolled()
            self.row_list.setModel(IndexModel(self.verticalHeader()))
            self.row_list.setCurrentIndex(0)
        return result

    def has_frozen_row(self) -> bool:
        return self.frozen_table.isVisible() and self.frozen_table.model()

    def enable_presenter_mode(self, enabled: bool) -> None:
        self._pres_mode = enabled
        if self.editor:
            self.editor.enable_presenter_mode(enabled)

    def currentIndex(self):
        table_idx = super().currentIndex()
        frozen_idx = self.frozen_table.currentIndex()
        return frozen_idx if frozen_idx.isValid() else table_idx

    def add_column_after_current(self):
        if self.has_frozen_row():
            self.frozen_table.add_column_after_current()
        else:
            super().add_column_after_current()

    def add_row_after_current(self):
        if self.has_frozen_row():
            self.frozen_table.add_row_after_current()
        else:
            super().add_row_after_current()

    def _on_rows_about_to_be_removed(self, parent: QModelIndex, first: int, last: int) -> None:
        if self._view_mode == TableViewMode.SingleRow:  # noqa: SIM102
            if self._exclusive_row >= first and self._exclusive_row <= last:
                incr = 1 if self._exclusive_row < self.model().rowCount() - 1 else -1
                self.scroll_by(incr)

    def _on_rows_inserted(self, parent: QModelIndex, first: int, last: int) -> None:
        if self._view_mode == TableViewMode.SingleRow:
            for row in range(first, last + 1):
                self.hideRow(row)

    # Editor functions

    @property
    def editor(self):
        return super().editor if super().editor else self.frozen_table.editor

    @pyqtSlot(CellEditor)
    def on_editor_opened(self, editor: CellEditor) -> None:
        """Connects the cell editor with the signals to notify the editor"""
        StandardLogger.debug(
            f"Editor opened '{editor}' at {self.currentIndex().row()}|{self.currentIndex().column()}",
            extra={"sender": "TABLE"},
        )
        if editor:
            self.cache_editor(editor)
            if self.has_frozen_row():
                self.frozen_table.close_active_editor()
            self._editor.set_toolset_reference(self._toolset_reference)
            self._editor.selectionModel().currentChanged.connect(
                self.currentEditorIndexChanged.emit
            )
            self._editor.elementActivated.connect(self._on_element_activated)
            self.editingLevelChanged.emit(self.editing_level())
            if self._editor.model():
                self._editor.model().modelChanged.connect(self.changeMade.emit)
                self._editor.model().dataChanged.connect(self.changeMade.emit)

    def close_active_editor(self, hint=QStyledItemDelegate.EndEditHint.NoHint):
        if self.has_frozen_row() and self.frozen_table.state() == QTableView.State.EditingState:
            self.frozen_table.close_active_editor(hint)
        else:
            super().close_active_editor(hint)

    def set_toolset_reference(self, toolsets):
        super().set_toolset_reference(toolsets)
        self.frozen_table.set_toolset_reference(toolsets)

    # Scrolling behaviour

    def _on_vsection_moved(self, logicalIndex, oldVisualIndex, newVisualIndex):
        super()._on_vsection_moved(logicalIndex, oldVisualIndex, newVisualIndex)
        self._top_idx = self.indexAt(QPoint(0, 0))
        self.on_vslider_range_changed(0, self.verticalScrollBar().maximum())

    def on_vslider_range_changed(self, min: int, max: int) -> None:
        if self.model() and self._view_mode == TableViewMode.Table:
            if min != max and self.model():
                self.verticalScrollBar().blockSignals(True)
                last_row_height = self.sizeHintForRow(
                    self.verticalHeader().logicalIndex(self.model().rowCount() - 1)
                )
                added_height = self.height() - last_row_height
                if added_height > 0:
                    self.verticalScrollBar().setMaximum(max + added_height)
                else:
                    self.verticalScrollBar().setMaximum(max + 200)
                self.verticalScrollBar().blockSignals(False)
            else:
                self.verticalScrollBar().blockSignals(True)
                # last_row_height = self.sizeHintForRow(
                #     self.verticalHeader().logicalIndex(self.model().rowCount() - 1)
                # )
                pos = sum(self.rowHeight(row) for row in range(self.model().rowCount() - 1))
                self.verticalScrollBar().setMaximum(pos)
                self.verticalScrollBar().blockSignals(False)

        self.on_vscrolled()

    def on_vscrolled(self) -> None:
        self._top_idx = self.indexAt(QPoint(0, 0))
        if self._top_idx.isValid():
            try:
                self.row_list.blockSignals(True)
                self.row_list.setCurrentIndex(
                    self.verticalHeader().visualIndex(self._top_idx.row())
                )
                self.row_list.blockSignals(False)
            except IndexError:
                pass

    def _on_hsection_moved(self, logicalIndex, oldVisualIndex, newVisualIndex):
        super()._on_hsection_moved(logicalIndex, oldVisualIndex, newVisualIndex)
        self._top_idx = self.indexAt(QPoint(0, 0))
        self.on_hslider_range_changed(0, self.horizontalScrollBar().maximum())

    def on_hscrolled(self) -> None:
        self._top_idx = self.indexAt(QPoint(0, 0))

    def on_hslider_range_changed(self, min: int, max: int) -> None:
        if self.model():
            self.horizontalScrollBar().blockSignals(True)
            if min != max:
                # self.frozen_table.horizontalScrollBar().blockSignals(True)
                last_col_width = self.columnWidth(
                    self.horizontalHeader().logicalIndex(self.model().columnCount() - 1)
                )
                added_width = self.width() - last_col_width
                if added_width > 0:
                    self.horizontalScrollBar().setMaximum(max + added_width - 30)
                    self.frozen_table.horizontalScrollBar().setMaximum(max + added_width - 30)
                else:
                    self.horizontalScrollBar().setMaximum(max + 200)
                    self.frozen_table.horizontalScrollBar().setMaximum(max + 200)
                # self.frozen_table.horizontalScrollBar().blockSignals(False)
            else:
                # self.frozen_table.horizontalScrollBar().blockSignals(True)
                pos = sum(self.columnWidth(col) for col in range(self.model().columnCount() - 1))
                self.horizontalScrollBar().setMaximum(pos)
                self.frozen_table.horizontalScrollBar().setMaximum(pos)
            self.horizontalScrollBar().blockSignals(False)
            # self.frozen_table.horizontalScrollBar().blockSignals(False)

    def iterate_column_indices(self, logical_stop: int) -> Iterator[int]:
        """Iterates visual indices from 0 to stop and returns their logical indices."""
        visual_stop = self.horizontalHeader().visualIndex(logical_stop)
        for visual_column in range(visual_stop):
            logical_column = self.horizontalHeader().logicalIndex(visual_column)
            yield logical_column

    def scroll_to_index(self, row: int, column: int) -> None:
        """Scrolls the view to the given logical 'row' and 'column'."""
        idx_row = max(row, 0)
        idx_col = max(column, 0)
        StandardLogger.debug(
            f"Go to logical index {idx_row} | {idx_col}",
            extra={"sender": "TABLE"},
        )

        if self._view_mode == TableViewMode.Table:
            model_index = self.model().index(idx_row, idx_col)
            # mapped = self.model().mapFromSource(model_index)
            if column == -1 and row >= 0:
                hvalue = self.horizontalScrollBar().value()
                self.scrollTo(model_index, QTableView.ScrollHint.PositionAtTop)
                self.horizontalScrollBar().setValue(hvalue)
            elif row == -1 and column >= 0:
                vvalue = self.verticalScrollBar().value()
                position = sum(
                    self.columnWidth(col) for col in self.iterate_column_indices(idx_col)
                )
                self.horizontalScrollBar().setValue(position)
                self.verticalScrollBar().setValue(vvalue)
            else:
                self.scrollTo(model_index, QTableView.ScrollHint.PositionAtTop)

        elif self._view_mode == TableViewMode.SingleRow:
            model_index = self.model().index(idx_row, idx_col)
            if row == -1 and column >= 0:
                vvalue = self.verticalScrollBar().value()
                position = sum(
                    self.columnWidth(col) for col in self.iterate_column_indices(idx_col)
                )
                self.horizontalScrollBar().setValue(position)
                self.verticalScrollBar().setValue(vvalue)
                return

            self.change_exclusive_row(self._exclusive_row, model_index.row())
            self.row_list.setCurrentIndex(self.verticalHeader().visualIndex(idx_row))

            if self.currentIndex().isValid() and self.currentIndex().row() != self._exclusive_row:
                self.setCurrentIndex(QModelIndex())

    def scroll_by(self, row_incr: int, column_incr=0) -> None:
        """Scroll the table by increasing/decreasing the visual index by the given row and column increment parameters. The frozen row index is skipped."""
        current_row = self.verticalHeader().visualIndex(self._top_idx.row())
        current_col = self.horizontalHeader().visualIndex(self._top_idx.column())

        dest_row = current_row + row_incr
        if dest_row == self.verticalHeader().visualIndex(self.frozen_table.frozen_row):
            dest_row += row_incr
        dest_column = current_col + column_incr

        if dest_row >= 0 and dest_row < self.row_list.count() and column_incr == 0:
            logical_dest_row = self.verticalHeader().logicalIndex(dest_row)
            self.scroll_to_index(logical_dest_row, -1)
        elif dest_column >= 0 and dest_column < self.model().columnCount() and row_incr == 0:
            logical_dest_column = self.horizontalHeader().logicalIndex(dest_column)
            self.scroll_to_index(-1, logical_dest_column)
        elif row_incr != 0 and column_incr != 0:
            logical_dest_row = self.verticalHeader().logicalIndex(dest_row)
            logical_dest_column = self.horizontalHeader().logicalIndex(dest_column)
            self.scroll_to_index(logical_dest_row, logical_dest_column)

    def scroll_to_current(self) -> None:
        if self.currentIndex().isValid():
            self.scroll_to_index(self.currentIndex().row(), self.currentIndex().column())

    def go_to_index(self, by_row: int, by_column: int) -> None:
        row_index = self.verticalHeader().visualIndex(self.currentIndex().row())
        col_index = self.horizontalHeader().visualIndex(self.currentIndex().column())

        row_index += by_row
        col_index += by_column

        row_index = max(row_index, 0)
        col_index = max(col_index, 0)

        new_index = self.model().index(
            self.verticalHeader().logicalIndex(row_index),
            self.horizontalHeader().logicalIndex(col_index),
        )

        if self.isRowHidden(row_index):
            self.scroll_to_index(row_index, col_index)

        if new_index.isValid():
            self.close_active_editor()
            self.edit(new_index)
            if row_index != self.frozen_table.frozen_row:
                self.setCurrentIndex(new_index)
            else:
                self.go_to_index(by_row, by_column)

    # View mode handling

    def set_view_mode(self, mode: TableViewMode) -> None:
        """Changed the view mode of the table. If 'Table' the entire table is shown. If 'SingleRow' only one row is shown at a time."""
        StandardLogger.debug(
            f"Change view mode to {mode}",
            extra={"sender": "TABLE"},
        )
        if mode == TableViewMode.Table:
            self._view_mode = mode
            self._exclusive_row = -1
            self.show_all_rows()
            self.on_vscrolled()
            self.on_vslider_range_changed(0, self.verticalScrollBar().maximum())

        elif mode == TableViewMode.SingleRow:
            if self._top_idx.isValid():
                self._exclusive_row = self._top_idx.row()
            else:
                self._exclusive_row = 0
            self._view_mode = mode

            self.show_only_row(self._exclusive_row)

            if self.currentIndex().isValid() and self.currentIndex().row() != self._exclusive_row:
                self.setCurrentIndex(QModelIndex())

    def change_exclusive_row(self, old: int, new: int) -> None:
        self.setRowHidden(old, True)
        self.setRowHidden(new, False)
        self._exclusive_row = new
        self._top_idx = self.indexAt(QPoint(0, 0))

    def show_only_row(self, visible_row: int) -> None:
        """Hides all rows except row with the given logical index."""
        for row in range(self.model().rowCount()):
            self.setRowHidden(row, row != visible_row)
        self._top_idx = self.indexAt(QPoint(0, 0))

    def show_all_rows(self) -> None:
        for row in range(self.model().rowCount()):
            self.setRowHidden(row, row == self.frozen_table.frozen_row)

    def freeze_current_row(self) -> None:
        if self.currentIndex().isValid():
            if self.currentIndex().row() == self.frozen_table.frozen_row:
                self.unfreeze_row()
            else:
                self.freeze_row(self.currentIndex())

    def freeze_row(self, idx: QModelIndex) -> None:
        """Make a row fixed on top of the table to be always visible."""
        self.close_active_editor()
        if self.has_frozen_row():
            self.row_list.model().clear_inactive_indices()

        if self._view_mode is TableViewMode.SingleRow:
            if self.currentIndex().row() == idx.row():
                incr = 1 if self.currentIndex().row() + 1 < self.model().rowCount() else -1
                self.scroll_by(incr)

        else:
            # Hide the row in the main table instead of using filter
            if self.has_frozen_row():
                self.verticalHeader().setSectionHidden(self.frozen_table.frozen_row, False)
            self.verticalHeader().setSectionHidden(idx.row(), True)

        self.row_list.model().add_inactive_index(idx)

        self.frozen_table.freeze_row(self.model(), idx.row())

        self.frozen_table.horizontalHeader().sectionResized.connect(
            lambda x, y, z: self.horizontalHeader().resizeSection(x, z)
        )
        self.horizontalHeader().setVisible(False)

    def unfreeze_row(self) -> None:
        """Unfreezes the current frozen row"""
        self.close_active_editor()
        self.row_list.model().clear_inactive_indices()
        if self._view_mode is TableViewMode.SingleRow:
            pass
        else:
            # Show the previously hidden row
            if self.frozen_table.frozen_row >= 0:
                self.verticalHeader().setSectionHidden(self.frozen_table.frozen_row, False)

        self.frozen_table.unfreeze()
        self.horizontalHeader().setVisible(True)

    # Special model editing behaviour

    def remove_current_row(self) -> None:
        """Removes specified row or if not current row"""
        model: TableModel = self.model()
        if self.currentIndex().isValid():
            rmv_row = self.currentIndex().row()
            if any(model.get_row(rmv_row)):
                result = QMessageBox.question(
                    None,
                    tr("Confirm removal"),
                    tr(
                        "This row has content. Are you sure you want to permanently remove this row?"
                    ),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                )
                if result == QMessageBox.StandardButton.Yes:
                    self.close_active_editor()
                    model.removeRow(rmv_row)

            else:
                self.close_active_editor()
                model.removeRow(rmv_row)

    def remove_current_column(self) -> None:
        """Removes column from model and clears clipboard if index with same column was copied"""
        model: TableModel = self.model()
        if self.currentIndex().isValid():
            rmv_col = self.currentIndex().column()
            if any(model.get_column(rmv_col)):
                result = QMessageBox.question(
                    None,
                    self.tr("Confirm removal"),
                    self.tr(
                        "This column has content. Are you sure you want to permanently remove this column?"
                    ),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                )
                if result == QMessageBox.StandardButton.Yes:
                    self.close_active_editor()
                    model.removeColumn(rmv_col)
            else:
                self.close_active_editor()
                model.removeColumn(rmv_col)

    def keyPressEvent(self, e: QKeyEvent):
        if Qt.KeyboardModifier.ControlModifier in e.keyCombination().keyboardModifiers():
            match e.key():
                case Qt.Key.Key_Down:
                    self.scroll_by(1)
                    e.accept()
                    return
                case Qt.Key.Key_Up:
                    self.scroll_by(-1)
                    e.accept()
                    return
                case Qt.Key.Key_Right:
                    self.scroll_by(0, 1)
                    e.accept()
                    return
                case Qt.Key.Key_Left:
                    self.scroll_by(0, -1)
                    e.accept()
                    return

        elif Qt.KeyboardModifier.AltModifier in e.keyCombination().keyboardModifiers():
            e.ignore()
            return

        elif not e.modifiers():
            match e.key():
                case Qt.Key.Key_Down:
                    self.go_to_index(1, 0)
                    e.accept()
                    return
                case Qt.Key.Key_Up:
                    self.go_to_index(-1, 0)
                    e.accept()
                    return
                case Qt.Key.Key_Right:
                    self.go_to_index(0, 1)
                    e.accept()
                    return
                case Qt.Key.Key_Left:
                    self.go_to_index(0, -1)
                    e.accept()
                    return

        super().keyPressEvent(e)

    def wheelEvent(self, ev: QWheelEvent):
        if self._view_mode == TableViewMode.SingleRow:
            if ev.angleDelta().y() >= 15:
                self.scroll_by(-1)
            elif ev.angleDelta().y() <= -15:
                self.scroll_by(1)
        super().wheelEvent(ev)

    def dropEvent(self, event):
        self.frozen_table.close_active_editor()
        super().dropEvent(event)

    def contextMenuEvent(self, ev: QContextMenuEvent):
        index = self.indexAt(ev.pos())
        print(f"Context menu opened at index: {index.row()}|{index.column()}")
        if index.isValid():
            self.setCurrentIndex(index)
            self.menu.open_(
                ev.globalPos(),
                ClipboardStatus.content_type() == ClipboardContent.CopiedIndex,
                self.has_frozen_row() and index.row() == self.frozen_table.frozen_row,
            )
            self.close_active_editor()
        return super().contextMenuEvent(ev)


class FrozenRowTable(BaseTable):
    unfrozen = pyqtSignal()
    sizeChanged = pyqtSignal(int)

    def __init__(self, parent_table: Table, parent=None):
        super().__init__(parent)
        self._table = parent_table
        self._frozen = False
        self._frozen_row = -1

        self.setVisible(False)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        self.setSizeAdjustPolicy(QTableView.SizeAdjustPolicy.AdjustToContentsOnFirstShow)
        self.horizontalScrollBar().rangeChanged.connect(self.sync_scroll_bar_max)
        self.horizontalHeader().sectionMoved.connect(
            lambda x, y, z: self._table.horizontalHeader().moveSection(y, z)
        )
        self.verticalHeader().sectionMoved.disconnect()

        self.setContextMenuPolicy(Qt.ContextMenuPolicy.DefaultContextMenu)

    def model(self) -> TableModel | None:
        return super().model()

    @property
    def frozen_row(self) -> int:
        return self._frozen_row

    def setModel(self, model):
        if model:
            result = super().setModel(model)
            if result:
                model.rowsInserted.connect(lambda: self.verticalHeader().viewport().update())
                model.rowsInserted.connect(self._on_rows_inserted)
                model.rowsRemoved.connect(self._on_rows_removed)
                model.dataChanged.connect(self._update_size)
            return result
        return super().setModel(model)

    def freeze_row(self, model: TableModel, visible_source_idx: int) -> None:
        self._frozen_row = visible_source_idx

        self.hide()
        if self.model():
            self.setModel(None)
        self.setModel(model)

        if not self._frozen:
            self.horizontalHeader().restoreState(self._table.horizontalHeader().saveState())
            self.verticalHeader().restoreState(self._table.verticalHeader().saveState())
            self._frozen = True

        if visible_source_idx >= 0:
            # Show only the frozen row - hide all others
            for row in range(self.model().rowCount()):
                if row != visible_source_idx:
                    self.verticalHeader().setSectionHidden(row, True)
                else:
                    self.verticalHeader().setSectionHidden(row, False)

        self.show()
        self.sizeChanged.emit(self.rowHeight(self._frozen_row) + 35)

    def unfreeze(self) -> None:
        self.setModel(None)
        self._frozen_row = -1
        self._frozen = False
        self.hide()

    def on_editor_opened(self, editor: CellEditor | None):
        if not editor:
            return
        self._table.close_active_editor()
        super().on_editor_opened(editor)
        self._editor.selectionModel().currentChanged.connect(
            self._table.currentEditorIndexChanged.emit
        )
        self._table.editingLevelChanged.emit(self.editing_level())

    def paste_index(self, mime_data):
        super().paste_index(mime_data)
        self.sizeChanged.emit(self.sizeHint().height())

    def add_column_after_current(self) -> None:
        if self._table.currentIndex().isValid():
            logical_current = self._table.currentIndex().column()
            visual_current = self.horizontalHeader().visualIndex(logical_current)

            new_logical = self.model().columnCount()
            self.model().insertColumn(new_logical)

            self.horizontalHeader().moveSection(new_logical, visual_current + 1)

    def add_row_after_current(self) -> None:
        if self._table.currentIndex().isValid():
            logical_current = self._table.currentIndex().row()
            visual_current = self._table.verticalHeader().visualIndex(logical_current)

            new_logical = self.model().rowCount()
            self.model().insertRow(new_logical)

            self._table.verticalHeader().moveSection(new_logical, visual_current + 1)

    def _update_size(self) -> None:
        self.sizeChanged.emit(self.sizeHint().height())
        # self.freeze_row(self.model(), self.frozen_row)

    def _on_rows_inserted(self, parent: QModelIndex, first: int, last: int) -> None:
        for row in range(first, last + 1):
            self.verticalHeader().setSectionHidden(row, True)

    def _on_rows_removed(self, parent: QModelIndex, first: int, last: int) -> None:
        if self.frozen_row <= last and self.frozen_row >= first:
            self.unfrozen.emit()

    def sync_scroll_bar_max(self) -> None:
        parent_max = self._table.horizontalScrollBar().maximum()
        if parent_max != self.horizontalScrollBar().maximum():
            self.horizontalScrollBar().blockSignals(True)
            self.horizontalScrollBar().setMaximum(parent_max)
            self.horizontalScrollBar().blockSignals(False)

    def dropEvent(self, event):
        self._table.close_active_editor()
        super().dropEvent(event)
        if event.isAccepted():
            self.sizeChanged.emit(self.sizeHint().height())

    def sizeHint(self) -> QSize:
        if self.model():
            height = self.rowHeight(self._frozen_row) + 35
            return QSize(self.width(), height)
        else:
            return super().sizeHint()

    def update_row_geometries(self, index: QModelIndex = QModelIndex()):  # noqa: B008
        super().update_row_geometries(index)
        self._table.update_row_geometries(index)
        self.sizeChanged.emit(self.sizeHint().height())

    def wheelEvent(self, ev: QWheelEvent):
        if ev.angleDelta().x() != 0:
            self._table.wheelEvent(ev)
        return super().wheelEvent(ev)

    def contextMenuEvent(self, ev: QContextMenuEvent):
        index = self.indexAt(ev.pos())
        if index.isValid():
            self.setCurrentIndex(index)
            self._table.menu.open_(
                ev.globalPos(),
                ClipboardStatus.content_type() == ClipboardContent.CopiedIndex,
                index.row() == self.frozen_row,
            )
            self._table.close_active_editor()
        return super().contextMenuEvent(ev)


class TableMenu(QMenu):
    def __init__(self, parent=None):
        super().__init__(parent)
        # self.ac_cut_cell = self.addAction(self.tr("Cut Cell"))
        self.ac_copy_cell = self.addAction(SvgIcon(":/common/copy"), self.tr("Copy Cell"))
        self.ac_paste_cell = self.addAction(SvgIcon(":/common/paste"), self.tr("Paste Cell"))
        self.ac_paste_cell.setEnabled(False)
        self.addSeparator()
        self.menu_element = self.addMenu(self.tr("Add to cell"))
        self.addSeparator()
        self.ac_insert_row = self.addAction(
            SvgIcon(":/common/add_row"), self.tr("Insert row below")
        )
        self.ac_insert_column = self.addAction(
            SvgIcon(":/common/add_column"), self.tr("Insert column right")
        )
        self.ac_remove_row = self.addAction(SvgIcon(":/common/remove_row"), self.tr("Remove row"))
        self.ac_remove_column = self.addAction(
            SvgIcon(":/common/remove_column"), self.tr("Remove column")
        )
        self.addSeparator()
        self.ac_freeze_row = self.addAction(self.tr("Freeze selected row"))

    def open_(self, globalPos: QPoint, valid_clipboard: bool, index_is_frozen: bool) -> None:
        self.ac_paste_cell.setEnabled(valid_clipboard)
        if index_is_frozen:
            self.ac_freeze_row.setText(self.tr("Unfreeze selected row"))
        else:
            self.ac_freeze_row.setText(self.tr("Freeze selected row"))
        self.exec(globalPos)
