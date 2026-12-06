import importlib
from functools import cache
from pathlib import Path

from nativeelements.baseelement import BaseElementDefinitions, BaseElementModel, BaseElementToolset
from PyQt6.QtCore import QByteArray, QDataStream, QIODevice, QMimeData
from tcha.error import StandardLogger
from tcha.resmanager import ResourceContainer

"""
Module to import element modules.
"""

# Change if new elements have been implemented
NATIVE_ELEMENTS = {
    "TextElement": {
        "module": "nativeelements.textelement",
        "definitions": "TextElementDefinitions",
        "model": "TextModel",
        "editor": "TextEditor",
        "delegate": "TextDelegate",
        "toolset": "TextToolset",
    },
    "PictureElement": {
        "module": "nativeelements.pictureelement",
        "definitions": "PictureElementDefinitions",
        "model": "PictureModel",
        "editor": "PictureEditor",
        "delegate": "PictureDelegate",
        "toolset": "PictureToolset",
    },
    "AudioElement": {
        "module": "nativeelements.audioelement",
        "definitions": "AudioElementDefinitions",
        "model": "AudioModel",
        "editor": "AudioEditor",
        "delegate": "AudioDelegate",
        "toolset": "AudioToolset",
    },
}

# Native elements' getters


@cache
def get_all_definitions() -> dict[str, BaseElementDefinitions]:
    return {
        key: getattr(importlib.import_module(val["module"]), val["definitions"])
        for key, val in NATIVE_ELEMENTS.items()
    }


@cache
def compatible_mime_types() -> frozenset[str]:
    mime_types = set()
    definitions = get_all_definitions()
    for definition in definitions.values():
        def_mime_types = set(definition.mime_types())
        mime_types.symmetric_difference_update(def_mime_types)
    return frozenset(mime_types)


@cache
def get_definitions(name: str) -> BaseElementDefinitions | None:
    """Returns element definition of name 'name'. Returns None if definition does not exist."""
    try:
        return getattr(
            importlib.import_module(NATIVE_ELEMENTS[name]["module"]),
            NATIVE_ELEMENTS[name]["definitions"],
        )
    except AttributeError:
        return None


def definition_for_mime_data(mime_data: QMimeData) -> BaseElementDefinitions | None:
    """Return the element definition that supports the mime data"""
    definitions = get_all_definitions()
    for definition in definitions.values():
        if definition.supports_mime_data(mime_data):
            return definition
    return None


def get_toolsets() -> dict[str, BaseElementToolset]:
    """Returns all available toolsets as dictionary with element name as key and toolset as value."""
    return {
        key: getattr(importlib.import_module(val["module"]), val["definitions"])
        for key, val in NATIVE_ELEMENTS.items()
    }


def decode_element_data(rescont: ResourceContainer, bytearr: QByteArray) -> list[BaseElementModel]:
    """Decodes the bytes to a list of elements"""
    stream = QDataStream(bytearr, QIODevice.OpenModeFlag.ReadOnly)
    models = []
    while not stream.atEnd():
        name = stream.readQString()
        definition = get_definitions(name)
        if definition:
            resource = stream.readQString()
            if resource:
                resobj = rescont.save(definition.type(), Path(resource))
            else:
                resobj = rescont.create(definition.type())
            device = stream.device()
            if device:
                model = definition.model_from_bytes(resobj, stream)
                if model:
                    models.append(model)
        else:
            StandardLogger.error(
                f"Decoding element data failed: No definition for {name}",
                extra={"sender": "TABLEMODEL"},
            )
            break
    StandardLogger.debug(f"Decoded models: {models}", extra={"sender": "TABLEMODEL"})
    return models
