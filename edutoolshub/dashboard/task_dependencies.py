from django.db import transaction

from .models import Todo, TodoDependency


def dependency_would_cycle(todo_id, prerequisite_id):
    """Return true when prerequisite already depends, directly or indirectly, on todo."""
    if todo_id == prerequisite_id:
        return True

    checked_task_ids = set()
    task_ids_to_check = {prerequisite_id}
    while task_ids_to_check:
        if todo_id in task_ids_to_check:
            return True
        checked_task_ids.update(task_ids_to_check)
        next_prerequisite_ids = set(
            TodoDependency.objects.filter(todo_id__in=task_ids_to_check).values_list(
                "prerequisite_id", flat=True
            )
        )
        task_ids_to_check = next_prerequisite_ids - checked_task_ids
    return False


def create_task_dependency(user, todo_id, prerequisite_id):
    """Create an owner-scoped dependency after locking that owner's task graph."""
    with transaction.atomic():
        owned_task_ids = list(
            Todo.objects.select_for_update()
            .filter(user=user)
            .order_by("pk")
            .values_list("pk", flat=True)
        )
        if todo_id not in owned_task_ids or prerequisite_id not in owned_task_ids:
            return False, "Choose tasks from your own workspace."
        if dependency_would_cycle(todo_id, prerequisite_id):
            return False, "This dependency would create a cycle."
        TodoDependency.objects.get_or_create(
            todo_id=todo_id, prerequisite_id=prerequisite_id
        )
    return True, "Task prerequisite saved."
