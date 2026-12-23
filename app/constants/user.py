"""Constants of the user account domain."""

# Upper bound of distinct keys in ``users.preferences``: the bag holds a
# handful of display toggles, the limit only stops a runaway client.
USER_PREFERENCES_MAX_KEYS = 50
