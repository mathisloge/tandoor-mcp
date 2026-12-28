# Fed to `manage.py shell` inside the throwaway Tandoor: a user, the space "mcp-test", and an API token (printed).
import uuid
from datetime import timedelta
from django.contrib.auth.models import User
from django.utils import timezone
from oauth2_provider.models import AccessToken
from cookbook.helper.permission_helper import create_space_for_user
user = User.objects.create_user("mcp_test")
create_space_for_user(user, "mcp-test")
token = AccessToken.objects.create(user=user, token=f"tda_{uuid.uuid4().hex}", scope="read write", expires=timezone.now() + timedelta(days=1))
print(token.token)
