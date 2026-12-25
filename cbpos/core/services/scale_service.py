from decimal import Decimal


class ScaleService:
    """
    Service for parsing price-embedded barcodes from electronic scales.
    Supports EAN-13 format with configurable prefix and decimal places.

    Standard Format: PP IIIII WWWWW C
    - PP: Prefix (default '20')
    - IIIII: Product ID (5 digits)
    - WWWWW: Weight/Price (5 digits)
    - C: Checksum (1 digit)
    """

    # Default configuration
    DEFAULT_PREFIX = "20"
    DEFAULT_DECIMAL_PLACES = 3

    # EAN-13 barcode field positions (PP IIIII WWWWW C)
    PRODUCT_ID_START = 2
    PRODUCT_ID_END = 7
    WEIGHT_START = 7
    WEIGHT_END = 12

    @staticmethod
    def parse_barcode(
        barcode: str,
        prefix: str | None = None,
        decimal_places: int | None = None,
    ) -> dict | None:
        """
        Parse a price-embedded barcode from an electronic scale.

        Args:
            barcode (str): The 13-digit EAN-13 barcode
            prefix (str, optional): Expected prefix (default '20')
            decimal_places (int, optional): Decimal places for weight (default 3)

        Returns:
            dict: {'product_id': int, 'qty': Decimal, 'is_weighted': True}
            None: If barcode doesn't match format or validation fails

        Example:
            >>> ScaleService.parse_barcode('2012345006780')
            {'product_id': 12345, 'qty': Decimal('6.780'), 'is_weighted': True}
        """
        # Use defaults if not provided
        prefix = prefix or ScaleService.DEFAULT_PREFIX
        # 0 is a real setting (whole units), so only None falls back
        if decimal_places is None:
            decimal_places = ScaleService.DEFAULT_DECIMAL_PLACES

        # Validate barcode length
        if not barcode or len(barcode) != 13:
            return None

        # Check if barcode starts with the expected prefix
        if not barcode.startswith(prefix):
            return None

        id_start = len(prefix)
        if not (1 <= id_start < ScaleService.PRODUCT_ID_END):
            return None

        try:
            product_id_str = barcode[id_start : ScaleService.PRODUCT_ID_END]
            weight_str = barcode[ScaleService.WEIGHT_START : ScaleService.WEIGHT_END]

            # Validate checksum (EAN-13 algorithm)
            if not ScaleService._validate_ean13_checksum(barcode):
                return None

            # Parse product ID
            product_id = int(product_id_str)

            # Parse weight with decimal places
            weight_value = int(weight_str)
            divisor = 10**decimal_places
            quantity = Decimal(weight_value) / Decimal(divisor)

            return {"product_id": product_id, "qty": quantity, "is_weighted": True}

        except (ValueError, IndexError):
            return None

    @staticmethod
    def _validate_ean13_checksum(barcode: str) -> bool:
        """
        Validate EAN-13 checksum using the standard algorithm.

        Args:
            barcode (str): 13-digit barcode

        Returns:
            bool: True if checksum is valid
        """
        if len(barcode) != 13:
            return False

        try:
            # EAN-13 checksum algorithm
            # Sum odd positions (1st, 3rd, 5th...) and multiply by 1
            # Sum even positions (2nd, 4th, 6th...) and multiply by 3
            # Add both sums, subtract from next multiple of 10
            odd_sum = sum(int(barcode[i]) for i in range(0, 12, 2))
            even_sum = sum(int(barcode[i]) for i in range(1, 12, 2))

            total = odd_sum + (even_sum * 3)
            checksum = (10 - (total % 10)) % 10

            return checksum == int(barcode[12])

        except (ValueError, IndexError):
            return False

    @staticmethod
    def is_scale_barcode(barcode: str, prefix: str | None = None) -> bool:
        """
        Check if a barcode is a scale-generated barcode.

        Args:
            barcode (str): The barcode to check
            prefix (str, optional): Expected prefix (default '20')

        Returns:
            bool: True if barcode matches scale format
        """
        prefix = prefix or ScaleService.DEFAULT_PREFIX
        return barcode is not None and len(barcode) == 13 and barcode.startswith(prefix) and barcode.isdigit()
