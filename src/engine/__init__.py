"""Engine package with lazy exports so public web avoids heavy ML imports."""

__all__ = ["PrescriptiveEngine", "DemandForecaster"]


def __getattr__(name: str):
    if name == "PrescriptiveEngine":
        from src.engine.recommender import PrescriptiveEngine

        return PrescriptiveEngine
    if name == "DemandForecaster":
        from src.engine.forecaster import DemandForecaster

        return DemandForecaster
    raise AttributeError(f"module 'src.engine' has no attribute {name!r}")
