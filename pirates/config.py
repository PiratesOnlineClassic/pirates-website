import os
import json


class ConfigFile(object):

    def __init__(self, dictionary):
        self._dictionary = dictionary

    def __getitem__(self, name):
        return self._dictionary[name]

    def __iter__(self):
        return iter(self._dictionary)

    def keys(self):
        return self._dictionary.keys()

    def items(self):
        return self._dictionary.items()

    def values(self):
        return self._dictionary.values()

    def get_value(self, path, default=None):
        path = path.split('.')

        def find_value(tbl, keys, index=0, default=default):
            key = keys[index]
            try:
                if key not in tbl:
                    return default
                value = tbl[key]
                if index >= len(keys) - 1:
                    return value
                return find_value(value, keys, index=index+1)
            except:
                return default

        return find_value(self._dictionary, path)

    def has_value(self, path):
        return self.get_value(path) != None

    def merged(self, other):
        """Returns a copy of this config with the other config's values laid over it."""

        def merge(base, overlay):
            result = dict(base)
            for key, value in overlay.items():
                if isinstance(value, dict) and isinstance(result.get(key), dict):
                    result[key] = merge(result[key], value)
                else:
                    result[key] = value

            return result

        return ConfigFile(merge(self._dictionary, dict(other.items())))

    @classmethod
    def load_from_json(cls, json_string):
        return cls(json.load(json_string))

    @classmethod
    def load_from_json_file(cls, file_path):
        with open(file_path) as config_file:
            return cls(json.load(config_file))

    @classmethod
    def create_from_section(cls, section):
        return cls(section)
