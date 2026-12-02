from django.urls import path

from . import views
from .seo_views import robots, sitemap

urlpatterns = [
    path("", views.home, name="home"),
    path("notes/", views.notes, name="notes"),
    path("notes/<int:pk>/archive/", views.archive_note, name="archive-note"),
    path("notes/<int:pk>/pin/", views.pin_note, name="pin-note"),
    path("homework/", views.homework, name="homework"),
    path("homework/<int:pk>/steps/", views.homework_steps, name="homework-steps"),
    path("homework/steps/<int:pk>/convert/", views.convert_homework_step, name="convert-homework-step"),
    path("youtube/", views.youtube, name="youtube"),
    path("todo/", views.todo, name="todo"),
    path("todo/calendar/", views.todo_calendar, name="todo-calendar"),
    path("books/", views.books, name="books"),
    path("dictionary/", views.dictionary, name="dictionary"),
    path("wiki/", views.wiki, name="wiki"),
    path("resources/search/", views.resource_search, name="resource-search"),
    path("sitemap.xml", sitemap, name="sitemap"),
    path("robots.txt", robots, name="robots"),
    path("conversion/", views.conversion, name="conversion"),
    path("update_homework/<int:pk>", views.update_homework, name="update-homework"),
    path("update_todo/<int:pk>", views.update_todo, name="update-todo"),
    path("archive_todo/<int:pk>", views.archive_todo, name="archive-todo"),
    path("todo/bulk/", views.bulk_todo, name="bulk-todo"),
    path("todo/<int:pk>/subtasks/", views.todo_subtasks, name="todo-subtasks"),
    path("todo/<int:pk>/dependencies/", views.todo_dependencies, name="todo-dependencies"),
    path("todo/subtasks/<int:pk>/complete/", views.complete_todo_subtask, name="complete-todo-subtask"),
    path("todo/dependencies/<int:pk>/delete/", views.delete_todo_dependency, name="delete-todo-dependency"),
    path("delete_homework/<int:pk>", views.delete_homework, name="delete-homework"),
    path("edit_homework/<int:pk>", views.edit_homework, name="edit-homework"),
    path("delete_todo/<int:pk>", views.delete_todo, name="delete-todo"),
    path("edit_todo/<int:pk>", views.edit_todo, name="edit-todo"),
    path("delete_note/<int:pk>", views.delete_note, name="delete-note"),
    path("edit_note/<int:pk>", views.edit_note, name="edit-note"),
    path("notes_detail/<int:pk>", views.NotesDetailView.as_view(), name="notes-detail"),
]
