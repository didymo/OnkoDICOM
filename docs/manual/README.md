# OnkoDICOM User Manual (2025)

The LaTeX source of the OnkoDICOM user manual. The PDF is built from it, not committed.

## Licence

The manual is licensed under the GNU Lesser General Public License, version 2.1, the same licence as OnkoDICOM itself (see `LICENSE` at the repository root). Ashley Maher (OnkoDICOM project lead) confirmed this licence for the documentation, November 2026. For this manual, the "source" in the licence's sense is the `.tex` files, the bibliography and the images in this directory.

## Building

From this directory, with TeX Live (pdflatex and biber):

    latexmk -pdf main.tex

latexmk runs pdflatex, biber and the extra passes. In TeXShop, choose the **pdflatexmk** engine, and use File → Trash Aux Files first if an earlier build left stale auxiliary files.
