from setuptools import find_packages, setup

setup(
    name="vein-lang",
    version="0.1.0",
    packages=find_packages(include=["vein*"]),
    entry_points={"console_scripts": ["vein=vein.cli:main"]},
    python_requires=">=3.10",
)
