/// Connection of a device to a server: server address and the device token.
///
/// The supervisor prints it as a QR code (python -m stowmesh.api device CODE --server URL):
///   stowmesh://connect?server=http%3A%2F%2F10.0.0.5%3A8080&token=...
/// A scanner reads the QR code like any other barcode, so no camera is needed.
class ConnectLink {
  const ConnectLink(this.server, this.token);

  final String server;
  final String token;

  static const scheme = 'stowmesh';

  /// The link from a scan, or null when the text is not a connection link.
  static ConnectLink? parse(String text) {
    final Uri u;
    try {
      u = Uri.parse(text.trim());
    } on FormatException {
      return null;
    }
    if (u.scheme != scheme || u.host != 'connect') return null;
    final server = u.queryParameters['server']?.trim() ?? '';
    final token = u.queryParameters['token']?.trim() ?? '';
    if (server.isEmpty || token.isEmpty) return null;
    return ConnectLink(server, token);
  }

  String format() =>
      Uri(scheme: scheme, host: 'connect', queryParameters: {'server': server, 'token': token}).toString();
}
