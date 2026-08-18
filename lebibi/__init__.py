# A second twin.* extension gets its own ext folder on sys.path. Without this
# the first one imported would shadow the other's twin package.
__path__ = __import__("pkgutil").extend_path(__path__, __name__)
