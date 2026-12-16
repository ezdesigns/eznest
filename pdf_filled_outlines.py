"""Review a dedicated filled contour layer only when it matches the printed sheet."""
import math

from shapely import Point, Polygon, STRtree, box


class FilledOutlines:
    def __init__(self, layer, page):
        self.layer, self.page = layer, page
        self.shapes, self.images = [], []
        self.invalid = False

    def add(self, paths, layers, state, clipping, strokes, operation):
        # A mixed, partial or compound layer is not a sticker template.
        if (self.invalid or len(self.shapes) >= 2000 or layers != [self.layer]
                or clipping or strokes or state['fill'] or operation != 'contour'
                or len(paths) != 1 or not paths[0][2] or len(paths[0][0]) > 5000):
            self.invalid = True
            return
        self.shapes.append((paths[0][0], tuple(state['clips'])))

    def image(self, state):
        if self.invalid or len(self.images) >= 2000:
            self.invalid = True
            return
        from pdf_io import point
        self.images.append((Point(point(state['matrix'], (.5, .5))), tuple(state['clips'])))

    def review(self, bounds):
        from pdf_io import flattened_path, MM
        if self.invalid or not self.shapes or len(self.images) != len(self.shapes):
            return []
        crop = box(*bounds)
        images = STRtree([center for center, _ in self.images])
        shapes, result = [], []
        for commands, clips in self.shapes:
            points = flattened_path(commands)
            if not 3 <= len(points) <= 5000 or not all(math.isfinite(v) for p in points for v in p):
                return []
            shape = Polygon(points)
            if not shape.is_valid or shape.area * MM * MM < .01 or not crop.covers(shape):
                return []
            matches = images.query(shape, predicate='contains')
            if len(matches) != 1:
                return []
            center, masks = self.images[matches[0]]
            if (any(not clip.buffer(.001).covers(shape) for clip in clips)
                    or any(not clip.buffer(.001).covers(center) for clip in masks)):
                return []
            shapes.append(shape)
            result.append({'id':f'p{self.page+1}-filled{len(result)+1}', 'page':self.page,
                           'filledOutline':True, 'sourceLayers':[self.layer],
                           'commands':commands, 'pdfPoints':points})
        tree = STRtree(shapes)
        if any(len(tree.query(shape, predicate='intersects')) != 1 for shape in shapes):
            return []
        return result
