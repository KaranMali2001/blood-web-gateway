# Sources

All read on 1 Jan 2027.

- <https://www.iana.org/assignments/iana-ipv4-special-registry>, <https://www.iana.org/assignments/iana-ipv6-special-registry>: blocked address ranges
- <https://docs.cloud.google.com/storage/docs/access-control/signing-urls-manually>, <https://docs.cloud.google.com/storage/docs/access-control/signed-urls-v2>: `X-Goog-Signature`, `X-Goog-Credential`, `GoogleAccessId`
- <https://learn.microsoft.com/en-us/rest/api/storageservices/create-service-sas>: `sig`
- <https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/private-content-creating-signed-url-custom-policy.html>: `Policy`, `Signature`, `Key-Pair-Id`
- <https://raw.githubusercontent.com/boto/botocore/develop/botocore/auth.py>: S3 names (`X-Amz-Signature`, `X-Amz-Credential`, `X-Amz-Security-Token`, `AWSAccessKeyId`). The S3 doc pages return no text to a fetch; this is AWS's own client code.
- <https://octen.ai/pricing>, <https://docs.octen.ai/overview/pricing.md>, <https://docs.octen.ai/resources/faqs.md>: $5 given once; no expiry is mentioned

Price sources are in `config/gateway.example.toml`.
