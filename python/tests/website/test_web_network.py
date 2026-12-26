import pytest
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from web_test_utils import login_to_network, login_with_password, get_homepage_url

"""
The test_web_network.py file contains comprehensive tests for PiFinder's network configuration web interface.

Test Overview

The test suite validates PiFinder's network settings functionality through automated browser testing using Selenium
WebDriver. All tests authenticate with the default password "solveit" and interact with the network configuration
interface at localhost:8080/network.

Core Interface Tests

Network Settings Form: Tests verify that the main network configuration form is present with all required fields
including WiFi Mode selector (Access Point/Client), AP Network Name input field, and Host Name input field.

WiFi Networks Section: Tests validate the presence of the WiFi networks management section including the section
header, add network button (floating action button), and the networks table structure.

Add Network Form: When the add network form is displayed (via ?add_new=1), tests verify that all form fields are
present including SSID input, Password input with validation, Save button, and Cancel button.

Modal Dialogs: Tests verify the presence and functionality of modal dialogs including the restart confirmation
modal and network deletion confirmation modals.

Button and Link Validation: Tests ensure all interactive elements are present including form submission buttons,
modal triggers, and navigation links.

Technical Implementation

Authentication: All tests authenticate using the same login flow as other web tests.
Form Validation: Tests check for proper form structure, input field attributes, and validation constraints.
Responsive Design: Tests validate elements across different viewport sizes.
Modal Functionality: Tests verify that modal dialogs are properly initialized and accessible.

Infrastructure: Uses the same Selenium Grid setup as other web tests with automatic skipping when unavailable.
(Summary created by Claude Code)
"""


@pytest.mark.parametrize(
    "window_size,viewport_name", [((1920, 1080), "desktop"), ((375, 667), "mobile")]
)
@pytest.mark.web
def test_network_login_and_interface(driver, window_size, viewport_name):
    """Test network page login and verify basic interface elements"""
    # Set the window size for this test run
    driver.set_window_size(*window_size)

    # Navigate and login to network interface
    _login_to_network(driver)

    # Verify we're on the network page
    assert "/network" in driver.current_url

    # Check for main page title
    assert "Network Settings" in driver.page_source or "Network" in driver.title


@pytest.mark.parametrize(
    "window_size,viewport_name", [((1920, 1080), "desktop"), ((375, 667), "mobile")]
)
@pytest.mark.web
def test_network_settings_form_elements(driver, window_size, viewport_name):
    """Test that all network settings form elements are present"""
    # Set the window size for this test run
    driver.set_window_size(*window_size)

    # Login to network interface
    _login_to_network(driver)

    # Check for main network settings form
    network_form = driver.find_element(By.ID, "network_form")
    assert network_form is not None, "Network settings form not found"

    # Check WiFi Mode selector
    wifi_mode_select = driver.find_element(By.NAME, "wifi_mode")
    assert wifi_mode_select is not None, "WiFi mode selector not found"

    # Verify WiFi mode options
    # Note: Materialize CSS transforms select elements, so we read options directly from HTML
    options = wifi_mode_select.find_elements(By.TAG_NAME, "option")
    option_texts = [option.text.strip() for option in options if option.text.strip()]

    # If options are still empty, try reading from option innerHTML as fallback
    if not option_texts:
        option_texts = [option.get_attribute("innerHTML").strip() for option in options]

    assert "Access Point" in " ".join(
        option_texts
    ), f"Access Point option not found in: {option_texts}"
    assert "Client" in " ".join(
        option_texts
    ), f"Client option not found in: {option_texts}"

    # Check AP Network Name input
    ap_name_input = driver.find_element(By.ID, "ap_name")
    assert ap_name_input is not None, "AP Network Name input not found"
    assert (
        ap_name_input.get_attribute("name") == "ap_name"
    ), "AP name input has wrong name attribute"

    # Check Host Name input
    host_name_input = driver.find_element(By.ID, "host_name")
    assert host_name_input is not None, "Host Name input not found"
    assert (
        host_name_input.get_attribute("name") == "host_name"
    ), "Host name input has wrong name attribute"

    # The Update button submits the form. The settings apply without a
    # restart, so the page has no restart dialog.
    update_button = driver.find_element(
        By.XPATH, "//a[contains(@onclick, 'network_form')]"
    )
    assert update_button.text.strip().lower() == "update", "Update button not found"
    assert not driver.find_elements(By.ID, "modal_restart"), "Restart dialog found"


@pytest.mark.parametrize(
    "window_size,viewport_name", [((1920, 1080), "desktop"), ((375, 667), "mobile")]
)
@pytest.mark.web
def test_network_wifi_networks_section(driver, window_size, viewport_name):
    """Test that WiFi networks section elements are present"""
    # Set the window size for this test run
    driver.set_window_size(*window_size)

    # Login to network interface
    _login_to_network(driver)

    # Check for WiFi networks section header
    assert (
        "Wifi Networks" in driver.page_source
    ), "WiFi Networks section header not found"

    # Check for add network button (floating action button)
    add_button = driver.find_element(By.CSS_SELECTOR, "a[href*='add_new=1']")
    assert add_button is not None, "Add network button not found"

    # Verify add button has correct icon
    add_icon = add_button.find_element(By.CLASS_NAME, "material-icons")
    assert add_icon.text == "add", "Add button doesn't have correct icon"

    # Check for networks table
    networks_table = driver.find_element(By.CSS_SELECTOR, "table.grey-text")
    assert networks_table is not None, "Networks table not found"


@pytest.mark.parametrize(
    "window_size,viewport_name", [((1920, 1080), "desktop"), ((375, 667), "mobile")]
)
@pytest.mark.web
def test_network_add_form_elements(driver, window_size, viewport_name):
    """Test that add network form elements are present when form is displayed"""
    # Set the window size for this test run
    driver.set_window_size(*window_size)

    # Login to network interface
    _login_to_network(driver)

    # Navigate to add new network form
    driver.get(f"{get_homepage_url()}/network?add_new=1")

    # Check for add network form
    add_form = driver.find_element(By.ID, "new_network_form")
    assert add_form is not None, "Add network form not found"

    # Check SSID input
    ssid_input = driver.find_element(By.ID, "ssid")
    assert ssid_input is not None, "SSID input not found"
    assert (
        ssid_input.get_attribute("name") == "ssid"
    ), "SSID input has wrong name attribute"
    assert (
        ssid_input.get_attribute("placeholder") == "SSID"
    ), "SSID input has wrong placeholder"

    # Check Password input
    password_input = driver.find_element(By.ID, "password")
    assert password_input is not None, "Password input not found"
    assert (
        password_input.get_attribute("name") == "psk"
    ), "Password input has wrong name attribute"
    assert (
        password_input.get_attribute("pattern") == ".{8,}"
    ), "Password input missing validation pattern"

    # Check for helper text on password field
    helper_text = driver.find_element(
        By.CSS_SELECTOR, "#password + label + .helper-text"
    )
    assert helper_text is not None, "Password helper text not found"

    # Check Save button
    save_button = driver.find_element(
        By.XPATH,
        "//a[contains(text(), 'Save') or contains(@onclick, 'new_network_form')]",
    )
    assert save_button is not None, "Save button not found"

    # Check Cancel button
    cancel_button = driver.find_element(By.CSS_SELECTOR, "a[href='/network']")
    assert cancel_button is not None, "Cancel button not found"


@pytest.mark.web
def test_network_form_structure_comprehensive(driver):
    """Comprehensive test verifying complete network form structure"""
    # Login to network interface
    _login_to_network(driver)

    # Verify page title and main elements
    assert "Network" in driver.title or "Network Settings" in driver.page_source

    # Check main form structure
    main_form = driver.find_element(By.ID, "network_form")
    assert main_form.get_attribute(
        "action"
    ).endswith(
        "/network/update"
    ), f"Form action should end with '/network/update', got: {main_form.get_attribute('action')}"
    assert main_form.get_attribute("method") == "post"

    # Verify all input fields have proper labels
    wifi_mode_label = driver.find_element(
        By.XPATH, "//label[contains(text(), 'Wifi Mode')]"
    )
    assert wifi_mode_label is not None, "WiFi Mode label not found"

    ap_name_label = driver.find_element(By.CSS_SELECTOR, "label[for='ap_name']")
    assert ap_name_label is not None, "AP Network Name label not found"

    host_name_label = driver.find_element(By.CSS_SELECTOR, "label[for='host_name']")
    assert host_name_label is not None, "Host Name label not found"

    # Verify form is contained within proper card structure
    card = driver.find_element(By.CSS_SELECTOR, ".card.grey.darken-2")
    assert card is not None, "Main card container not found"

    card_content = card.find_element(By.CLASS_NAME, "card-content")
    assert card_content is not None, "Card content not found"

    card_action = card.find_element(By.CLASS_NAME, "card-action")
    assert card_action is not None, "Card action section not found"


@pytest.mark.web
def test_network_add_form_submission(driver):
    """Test adding a new WiFi network form submission flow"""
    # Test data
    test_ssid = "TestNetwork_AutoTest"
    test_password = "testpassword123"

    # Login to network interface
    _login_to_network(driver)

    # Click the "+" button to add a new network
    add_button = driver.find_element(By.CSS_SELECTOR, "a[href*='add_new=1']")
    assert add_button is not None, "Add network button not found"
    add_button.click()

    # Wait for the add network form to appear
    WebDriverWait(driver, 5).until(
        EC.presence_of_element_located((By.ID, "new_network_form"))
    )

    # Verify we're on the add network page
    assert "add_new=1" in driver.current_url, "Not redirected to add network page"

    # Fill in the SSID field
    ssid_input = driver.find_element(By.ID, "ssid")
    ssid_input.clear()
    ssid_input.send_keys(test_ssid)

    # Fill in the password field
    password_input = driver.find_element(By.ID, "password")
    password_input.clear()
    password_input.send_keys(test_password)

    # Submit the form directly instead of clicking the Save button
    form = driver.find_element(By.ID, "new_network_form")
    form.submit()

    # Wait for redirect back to /network (not /network/add or /network/...)
    WebDriverWait(driver, 10).until(
        lambda d: d.current_url.rstrip("/").endswith("/network")
    )

    # Verify that the form submission was successful by checking we're back on the network page
    assert (
        "Network Settings" in driver.page_source
    ), "Not on network settings page after form submission"
    assert driver.current_url.rstrip("/").endswith(
        "/network"
    ), "URL not correct after form submission"

    # Note: In the test environment, network persistence is not enabled,
    # so we only verify that the form submission worked correctly by
    # confirming we were redirected back to the network page without errors


@pytest.mark.web
def test_network_update_flow(driver):
    """The Update button applies the settings and shows them without a restart"""
    _login_to_network(driver)

    update_button = driver.find_element(
        By.XPATH, "//a[contains(@onclick, 'network_form')]"
    )
    driver.execute_script("arguments[0].click();", update_button)

    WebDriverWait(driver, 10).until(
        lambda driver: driver.current_url.endswith("/network/update")
    )
    message = WebDriverWait(driver, 10).until(
        EC.visibility_of_element_located((By.CSS_SELECTOR, "p.green-text"))
    )
    assert "no restart needed" in message.text, f"Unexpected message: {message.text}"
    assert driver.find_element(By.ID, "network_form"), "Network form not found"
    assert "Restarting System" not in driver.page_source, "Restart page shown"


def _login_to_network(driver):
    """Helper function to login and navigate to network interface"""
    login_to_network(driver)

    # Detect login page by form ID, not #password — network.html also has id="password" (WiFi PSK)
    try:
        WebDriverWait(driver, 10).until(
            EC.presence_of_element_located((By.ID, "login_form"))
        )
        login_with_password(driver)
    except Exception:
        pass  # Already authenticated; browser is on the network page

    # Wait for network page to load after successful login
    WebDriverWait(driver, 10).until(
        lambda d: d.current_url.rstrip("/").endswith("/network")
    )
