"""Benchmark selection is confined to this package."""
def create(name,*args):
    if name == 'tdc':
        from .tdc import TDCAdapter
        return TDCAdapter(*args)
    if name == 'naturebench':
        from .naturebench import NatureBenchAdapter
        return NatureBenchAdapter(*args)
    raise ValueError('Unknown benchmark: '+name)
