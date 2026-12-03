package vassalbridge.impl;

import vassalbridge.impl.DestinationResolver.Destination;
import vassalbridge.impl.MiniHttpServer.HttpException;

import javax.imageio.ImageIO;
import java.awt.Color;
import java.awt.Dimension;
import java.awt.Graphics2D;
import java.awt.Rectangle;
import java.awt.RenderingHints;
import java.awt.image.BufferedImage;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.concurrent.Callable;

/**
 * Renders VASSAL map regions to PNG screenshots on the Swing EDT and optionally
 * persists them to disk with crop metadata.
 */
public final class ScreenshotRenderer {

  @FunctionalInterface
  public interface EdtRunner {
    <T> T run(Callable<T> task) throws Exception;
  }

  @FunctionalInterface
  public interface AuthorizedMapLookup {
    VASSAL.build.module.Map findAuthorizedMap(String mapName, String viewerParam);
  }

  private static final class RenderResult {
    final byte[] pngBytes;
    final String mapName;
    final int width;
    final int height;
    final Rectangle cropBox;

    RenderResult(byte[] pngBytes, String mapName, int width, int height, Rectangle cropBox) {
      this.pngBytes = pngBytes;
      this.mapName = mapName;
      this.width = width;
      this.height = height;
      this.cropBox = cropBox;
    }
  }

  public MiniHttpServer.Response handleScreenshot(
      MiniHttpServer.Request req,
      EdtRunner edtRunner,
      AuthorizedMapLookup mapLookup) throws Exception {
    String mapName = req.param("map", "Map");
    String viewerParam = req.param("viewer", "public");
    String region = req.param("region");
    if (PieceSerializer.isBlank(region)) region = req.param("location");
    String zone = req.param("zone");
    String xParam = req.param("x");
    String yParam = req.param("y");
    int reqW = req.intParam("width", 1200);
    int reqH = req.intParam("height", 900);
    int maxSize = Math.max(64, Math.min(req.intParam("maxSize", 1600), 3000));
    String saveTo = req.param("saveTo");

    final String finalRegion = region;
    RenderResult result = edtRunner.run(() ->
        renderOnEdt(mapLookup, mapName, viewerParam, finalRegion, zone, xParam, yParam, reqW, reqH, maxSize));

    if (!PieceSerializer.isBlank(saveTo)) {
      return savePngToFile(new File(saveTo), result);
    }
    return MiniHttpServer.Response.binary(result.pngBytes, "image/png");
  }

  private static RenderResult renderOnEdt(
      AuthorizedMapLookup mapLookup,
      String mapName,
      String viewerParam,
      String region,
      String zone,
      String xParam,
      String yParam,
      int reqW,
      int reqH,
      int maxSize) throws IOException {
    VASSAL.build.module.Map m = mapLookup.findAuthorizedMap(mapName, viewerParam);
    Dimension mapDim = m.mapSize();
    if (mapDim == null || mapDim.width <= 0 || mapDim.height <= 0) {
      throw new HttpException(400, "Map '" + m.getMapName() + "' has no renderable dimensions");
    }

    Rectangle mapRect = computeMapRect(m, mapDim, region, zone, xParam, yParam, reqW, reqH);
    Rectangle compRect = m.mapToComponent(mapRect);
    if (compRect.width <= 0 || compRect.height <= 0) {
      throw new HttpException(400, "Computed empty screenshot bounds for map '" + m.getMapName() + "'");
    }

    double scale = 1.0;
    int maxComp = Math.max(compRect.width, compRect.height);
    if (maxComp > maxSize) {
      scale = (double) maxSize / (double) maxComp;
    }
    int outW = Math.max(1, (int) Math.round(compRect.width * scale));
    int outH = Math.max(1, (int) Math.round(compRect.height * scale));
    byte[] pngBytes = renderToPng(m, compRect, outW, outH, scale);
    return new RenderResult(pngBytes, m.getMapName(), outW, outH, mapRect);
  }

  private static Rectangle computeMapRect(
      VASSAL.build.module.Map m,
      Dimension mapDim,
      String region,
      String zone,
      String xParam,
      String yParam,
      int reqW,
      int reqH) {
    boolean hasCenter = !PieceSerializer.isBlank(region)
        || !PieceSerializer.isBlank(zone)
        || (!PieceSerializer.isBlank(xParam) && !PieceSerializer.isBlank(yParam));
    if (!hasCenter) {
      return new Rectangle(0, 0, mapDim.width, mapDim.height);
    }

    Map<String, Object> spec = new LinkedHashMap<>();
    spec.put("map", m.getMapName());
    if (!PieceSerializer.isBlank(region)) spec.put("region", region);
    if (!PieceSerializer.isBlank(zone)) spec.put("zone", zone);
    if (!PieceSerializer.isBlank(xParam) && !PieceSerializer.isBlank(yParam)) {
      spec.put("x", Integer.parseInt(xParam.trim()));
      spec.put("y", Integer.parseInt(yParam.trim()));
    }
    Destination d = DestinationResolver.resolveDestination(spec, m);
    int w = Math.max(100, Math.min(reqW, mapDim.width));
    int h = Math.max(100, Math.min(reqH, mapDim.height));
    int x0 = Math.max(0, Math.min(d.point.x - w / 2, mapDim.width - w));
    int y0 = Math.max(0, Math.min(d.point.y - h / 2, mapDim.height - h));
    return new Rectangle(x0, y0, w, h);
  }

  private static byte[] renderToPng(
      VASSAL.build.module.Map m, Rectangle compRect, int outW, int outH, double scale) throws IOException {
    BufferedImage img = new BufferedImage(outW, outH, BufferedImage.TYPE_INT_RGB);
    Graphics2D g = img.createGraphics();
    try {
      g.setRenderingHint(RenderingHints.KEY_INTERPOLATION, RenderingHints.VALUE_INTERPOLATION_BICUBIC);
      g.setRenderingHint(RenderingHints.KEY_ANTIALIASING, RenderingHints.VALUE_ANTIALIAS_ON);
      g.setColor(Color.WHITE);
      g.fillRect(0, 0, outW, outH);
      if (scale != 1.0) {
        g.scale((double) outW / compRect.width, (double) outH / compRect.height);
      }
      g.translate(-compRect.x, -compRect.y);
      m.paintRegion(g, compRect, null);
    } finally {
      g.dispose();
    }

    ByteArrayOutputStream baos = new ByteArrayOutputStream(64 * 1024);
    ImageIO.write(img, "png", baos);
    return baos.toByteArray();
  }

  private static MiniHttpServer.Response savePngToFile(File outFile, RenderResult res) throws IOException {
    File parent = outFile.getParentFile();
    if (parent != null && !parent.exists()) parent.mkdirs();
    try (FileOutputStream fos = new FileOutputStream(outFile)) {
      fos.write(res.pngBytes);
    }
    Map<String, Object> meta = new LinkedHashMap<>();
    meta.put("ok", true);
    meta.put("map", res.mapName);
    meta.put("path", outFile.getAbsolutePath());
    meta.put("width", res.width);
    meta.put("height", res.height);
    meta.put("bytes", res.pngBytes.length);
    Map<String, Object> cr = new LinkedHashMap<>();
    cr.put("x", res.cropBox.x);
    cr.put("y", res.cropBox.y);
    cr.put("width", res.cropBox.width);
    cr.put("height", res.cropBox.height);
    meta.put("mapCrop", cr);
    return MiniHttpServer.Response.ok(meta);
  }
}
