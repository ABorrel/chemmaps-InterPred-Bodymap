from django.apps import AppConfig 

class ChemmapsConfig(AppConfig):
    name = 'chemmaps'

    def ready(self):
        from django_server.db_config import install_search_path_hook

        install_search_path_hook()


