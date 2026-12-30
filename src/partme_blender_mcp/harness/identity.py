"""Stable object identity in addition to compatibility name lookup."""
from contextlib import contextmanager
from contextvars import ContextVar
from uuid import uuid4

from .errors import HarnessError


OBJECT_ID_KEY = 'partme_blender_object_id'
_reference_scope = ContextVar("blender_object_references", default=None)


@contextmanager
def object_references(references, *, inspecting):
    """让同一会话的命令共享临时引用，分发结束后恢复调用者上下文。"""
    token = _reference_scope.set((references, inspecting))
    try:
        yield
    finally:
        _reference_scope.reset(token)


def stored_object_id(obj):
    saved = obj.get(OBJECT_ID_KEY) if hasattr(obj, "get") else None
    return saved if isinstance(saved, str) else None


def _reference_key(obj):
    # session_uid 跨 RNA 包装对象稳定。持久标识一旦被外部改写，旧引用即失效。
    return (getattr(obj, "session_uid", None) or id(obj), stored_object_id(obj))


def _checkpoint_key(obj, saved_id):
    # 只在已验证的检查点两端匹配，不能在常规查询时按名称猜测旧 ID 的归属。
    return (obj.name, obj.type, obj.library.filepath if obj.library else None, saved_id)


def capture_references(objects, references):
    """冻结事务开始时仍有所有者的临时引用，不保存 RNA 指针。"""
    bindings = {}
    for obj in objects:
        key = _reference_key(obj)
        if key in references:
            owner = _checkpoint_key(obj, key[1])
            if owner in bindings:
                raise HarnessError("CHECKPOINT_FAILED", "ambiguous temporary object reference")
            bindings[owner] = references[key]
    return bindings


def restore_references(objects, bindings, references):
    """读档后重新取得 session_uid。全部定位成功后才替换会话引用表。"""
    restored = {}
    pending = bindings.copy()
    reserved = set(bindings.values())
    if len(reserved) != len(bindings):
        return False
    for obj in objects:
        key = _reference_key(obj)
        owner = _checkpoint_key(obj, key[1])
        if key[1] in reserved:
            return False
        if owner in bindings:
            if owner not in pending or key in restored:
                return False
            restored[key] = pending.pop(owner)
    if pending:
        return False
    references.clear()
    references.update(restored)
    return True


class ObjectResolver:
    def __init__(self, bpy_module):
        self.bpy = bpy_module
        self._fallback = {}

    def ensure_id(self, obj):
        current = obj.get(OBJECT_ID_KEY) if hasattr(obj, 'get') else self._fallback.get(id(obj))
        collisions = sorted((other for other in self.bpy.data.objects
                             if other is not obj and getattr(other, 'get', lambda *_: None)(OBJECT_ID_KEY) == current),
                            key=lambda other: other.name)
        if not isinstance(current, str) or not current.startswith('obj_') or collisions:
            # The alphabetic first owner retains an imported duplicate ID.
            owners = sorted([obj, *collisions], key=lambda other: other.name)
            if current and owners[0] is obj:
                return current
            references, inspecting = _reference_scope.get() or ({}, False)
            key = _reference_key(obj)
            current = references.get(key) or 'obj_' + uuid4().hex
            if inspecting:
                references[key] = current
                return current
            if hasattr(obj, '__setitem__'):
                obj[OBJECT_ID_KEY] = current
            else:
                self._fallback[id(obj)] = current
        return current

    def assign_new_id(self,obj):
        current='obj_'+uuid4().hex
        if hasattr(obj,'__setitem__'): obj[OBJECT_ID_KEY]=current
        else:self._fallback[id(obj)]=current
        return current

    def resolve(self, locator, *, required_type=None):
        if not isinstance(locator, dict):
            raise HarnessError('INVALID_ARGUMENT', 'object locator must be an object')
        name, stable_id = locator.get('name'), locator.get('objectId')
        if not name and not stable_id:
            raise HarnessError('INVALID_ARGUMENT', 'name or objectId is required')
        by_name = self.bpy.data.objects.get(name) if isinstance(name, str) else None
        references, _ = _reference_scope.get() or ({}, False)
        matches = [obj for obj in self.bpy.data.objects if stable_id and
                   (getattr(obj, 'get', lambda *_: None)(OBJECT_ID_KEY) == stable_id
                    or self._fallback.get(id(obj)) == stable_id
                    or (references and references.get(_reference_key(obj)) == stable_id))]
        if len(matches) > 1:
            matches.sort(key=lambda obj: obj.name)
            for duplicate in matches[1:]:
                self.ensure_id(duplicate)
            matches = matches[:1]
        by_id = matches[0] if matches else None
        if name and stable_id and by_name is not by_id:
            raise HarnessError('OBJECT_ID_MISMATCH', 'name and objectId identify different objects')
        obj = by_name if by_name is not None else by_id
        if obj is None:
            raise HarnessError('OBJECT_NOT_FOUND', 'object locator did not match an object')
        if required_type and obj.type not in required_type:
            raise HarnessError('OBJECT_TYPE_MISMATCH', f'object type must be one of {sorted(required_type)}')
        self.ensure_id(obj)
        return obj

    def receipt(self, obj):
        return {'name': obj.name, 'objectId': self.ensure_id(obj), 'type': obj.type}
