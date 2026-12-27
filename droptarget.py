"""Windows only: receive any number of files from Explorer in one call (COM IDropTarget).

Explorer passes at most 100 files to a command line verb. A DropTarget has no limit.
"""
import ctypes
from ctypes import HRESULT, POINTER, byref, c_long, c_void_p
from ctypes.wintypes import BOOL, DWORD, LONG, LPWSTR, POINTL, UINT, WORD

from comtypes import COMMETHOD, COMObject, GUID, IUnknown

CLSID = "{7D1B6A52-3C0E-4F2B-9A57-4E2C8B1F6D93}"

class FORMATETC(ctypes.Structure):
    _fields_ = [("cfFormat", WORD), ("ptd", c_void_p), ("dwAspect", DWORD), ("lindex", LONG), ("tymed", DWORD)]

class STGMEDIUM(ctypes.Structure):
    _fields_ = [("tymed", DWORD), ("hGlobal", c_void_p), ("pUnkForRelease", c_void_p)]

class IDropTarget(IUnknown):
    _iid_ = GUID("{00000122-0000-0000-C000-000000000046}")
    _methods_ = [
        COMMETHOD([], HRESULT, "DragEnter", (["in"], c_void_p, "data"), (["in"], DWORD, "keys"),
                  (["in"], POINTL, "point"), (["in"], POINTER(DWORD), "effect")),
        COMMETHOD([], HRESULT, "DragOver", (["in"], DWORD, "keys"), (["in"], POINTL, "point"),
                  (["in"], POINTER(DWORD), "effect")),
        COMMETHOD([], HRESULT, "DragLeave"),
        COMMETHOD([], HRESULT, "Drop", (["in"], c_void_p, "data"), (["in"], DWORD, "keys"),
                  (["in"], POINTL, "point"), (["in"], POINTER(DWORD), "effect"))]

class IClassFactory(IUnknown):
    _iid_ = GUID("{00000001-0000-0000-C000-000000000046}")
    _methods_ = [
        COMMETHOD([], HRESULT, "CreateInstance", (["in"], c_void_p, "outer"), (["in"], POINTER(GUID), "riid"),
                  (["in"], POINTER(c_void_p), "result")),
        COMMETHOD([], HRESULT, "LockServer", (["in"], BOOL, "lock"))]

def files_of(data):
    """File paths inside the IDataObject that Explorer hands over."""
    table = ctypes.cast(data, POINTER(POINTER(c_void_p))).contents
    get_data = ctypes.WINFUNCTYPE(c_long, c_void_p, POINTER(FORMATETC), POINTER(STGMEDIUM))(table[3])
    wanted, medium = FORMATETC(15, None, 1, -1, 1), STGMEDIUM()  # CF_HDROP in global memory
    if get_data(data, byref(wanted), byref(medium)) != 0:
        return []
    query = ctypes.windll.shell32.DragQueryFileW
    query.argtypes, query.restype = [c_void_p, UINT, LPWSTR, UINT], UINT
    paths = []
    for number in range(query(medium.hGlobal, 0xFFFFFFFF, None, 0)):
        buffer = ctypes.create_unicode_buffer(query(medium.hGlobal, number, None, 0) + 1)
        query(medium.hGlobal, number, buffer, len(buffer))
        paths.append(buffer.value)
    ctypes.windll.ole32.ReleaseStgMedium(byref(medium))
    return paths

# Methods with "this" as second argument get the raw COM arguments and return an HRESULT.
class DropTarget(COMObject):
    _com_interfaces_ = [IDropTarget]

    def __init__(self, callback):
        super().__init__()
        self.callback = callback

    def IDropTarget_DragEnter(self, this, data, keys, point, effect):
        effect[0] = 1  # copy
        return 0

    def IDropTarget_DragOver(self, this, keys, point, effect):
        effect[0] = 1
        return 0

    def IDropTarget_DragLeave(self, this):
        return 0

    def IDropTarget_Drop(self, this, data, keys, point, effect):
        effect[0] = 1
        self.callback(files_of(data))
        return 0

class Factory(COMObject):
    _com_interfaces_ = [IClassFactory]

    def __init__(self, callback):
        super().__init__()
        self.callback = callback

    def IClassFactory_CreateInstance(self, this, outer, riid, result):
        return DropTarget(self.callback).IUnknown_QueryInterface(None, riid, result)

    def IClassFactory_LockServer(self, this, lock):
        return 0

def serve(callback):
    """Offer the DropTarget while this program runs. The returned object must be kept."""
    factory = Factory(callback)
    pointer, cookie = factory.QueryInterface(IUnknown), DWORD()
    result = ctypes.windll.ole32.CoRegisterClassObject(
        byref(GUID(CLSID)), pointer, 4, 1, byref(cookie))  # local server, multiple use
    if result != 0:
        raise OSError(f"CoRegisterClassObject failed: {result}")
    return factory, pointer, cookie
