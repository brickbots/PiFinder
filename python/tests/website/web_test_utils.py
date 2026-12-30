"""
Shared utilities for web interface testing
"""

import os
import time
import requests
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC


def get_homepage_url():
    """
    Helper function to get the homepage URL from environment variable or default
    """
    return os.environ.get("PIFINDER_HOMEPAGE", "http://localhost")


def login_to_remote(driver):
    """Helper function to login to remote interface"""
    navigate_to_page(driver, "/remote")
    login_with_password(driver)
    # Wait until the browser is actually on /remote (not still on /login after redirect)
    WebDriverWait(driver, 15).until(
        lambda d: "/remote" in d.current_url and "/login" not in d.current_url
    )
    WebDriverWait(driver, 10).until(EC.presence_of_element_located((By.ID, "image")))


def login_to_logs(driver):
    """Helper function to login and navigate to logs page"""
    navigate_to_page(driver, "/logs")


def login_to_tools(driver):
    """Helper function to login and navigate to tools page"""
    navigate_to_page(driver, "/tools")


def login_to_locations(driver):
    """Helper function to login and navigate to locations page"""
    navigate_to_page(driver, "/locations")


def login_to_equipment(driver):
    """Helper function to login and navigate to equipment page"""
    navigate_to_page(driver, "/equipment")


def login_to_network(driver):
    """Helper function to login and navigate to network page"""
    navigate_to_page(driver, "/network")


def login_to_observations(driver):
    """Helper function to login and navigate to observations page"""
    navigate_to_page(driver, "/observations")


def press_keys(driver, keys):
    """
    Helper function to press keys on remote UI. "^" moves the cursor of the
    menu to its first item.
    """
    # Press each key in sequence
    for key_char in keys:
        # Map key characters to button IDs
        key_mapping = {
            "0": "0",
            "1": "1",
            "2": "2",
            "3": "3",
            "4": "4",
            "5": "5",
            "6": "6",
            "7": "7",
            "8": "8",
            "9": "9",
            "L": "LEFT",
            "R": "RIGHT",
            "U": "UP",
            "D": "DOWN",
            "←": "LEFT",
            "→": "RIGHT",
            "↑": "UP",
            "↓": "DOWN",
            "+": "PLUS",
            "-": "MINUS",
            "S": "SQUARE",
            "■": "SQUARE",
            "T": "altButton",
            "Z": "longButton",
            "W": "extra WAIT",
        }

        if key_char == "^":
            move_to_top(driver)
        elif key_char in key_mapping:
            if key_char == "W":
                time.sleep(1)
                continue

            button = driver.find_element(By.ID, key_mapping[key_char])
            button.click()
            time.sleep(0.2)

            # Extra delay after special button presses — Safari CSS updates need more than 1s
            if key_char in ["T", "Z"]:
                WebDriverWait(driver, 3).until(
                    lambda d: "pressed" in button.get_attribute("class")
                )

        time.sleep(0.5)


def press_keys_and_validate(driver, keys, expected_values, timeout=8):
    """
    Helper function to press keys on remote UI and validate response.
    Returns the API response dict.

    After pressing the keys, polls /api/current-selection until the expected
    state is seen or *timeout* seconds elapse.  This absorbs the async gap
    between the browser dispatching the last key's fetch() and the PiFinder UI
    process finishing its state transition.
    """
    # Get cookies from the selenium session for authentication
    cookies = {cookie["name"]: cookie["value"] for cookie in driver.get_cookies()}

    # Press the keys
    press_keys(driver, keys)

    # Poll until expected state matches or timeout
    deadline = time.monotonic() + timeout
    last_error = None
    while True:
        response = requests.get(
            f"{get_homepage_url()}/api/current-selection", cookies=cookies
        )
        assert response.status_code == 200, f"Expected 200, got {response.status_code}"
        data = response.json()
        assert isinstance(data, dict), "Response should be a JSON object"

        if not expected_values:
            return data

        try:
            recursive_dict_compare(data, expected_values)
            return data
        except AssertionError as e:
            last_error = e

        if time.monotonic() > deadline:
            raise last_error
        time.sleep(0.3)


def get_current_selection(driver) -> dict:
    """
    Fetch the current UI state from the API without pressing any keys.
    Returns the /api/current-selection response dict.
    """
    cookies = {cookie["name"]: cookie["value"] for cookie in driver.get_cookies()}
    response = requests.get(
        f"{get_homepage_url()}/api/current-selection", cookies=cookies
    )
    assert response.status_code == 200, f"Expected 200, got {response.status_code}"
    data = response.json()
    assert isinstance(data, dict), "Response should be a JSON object"
    return data


def move_to_top(driver) -> None:
    """
    Press UP until the cursor of the menu is on the first item. A fixed number
    of presses does not work: at the start of a list, two presses go to its end.
    """
    time.sleep(1)  # The keys before this one reach the UI process.
    index = get_current_selection(driver).get("current_index", 0)
    press_keys(driver, "U" * index)


def navigate_to_root_menu(driver) -> dict:
    """
    Navigate to the top-level PiFinder menu, landing on the Objects item.

    Sends LONG+LEFT to reset the navigation stack to root (also exits any
    active marking/context menu), then moves to the Start item at the top, then
    presses DOWN twice to land on Objects.

    Must be called while on the /remote page (i.e. after login_to_remote).
    Returns the /api/current-selection response dict.
    """
    return press_keys_and_validate(
        driver,
        "ZL^DD",
        {
            "ui_type": "UITextMenu",
            "title": "PiFinder",
            "current_item": "Objects",
        },
    )


def navigate_to_page(driver, page_path):
    """
    Generic helper function to navigate to any page on the web interface
    Handles both desktop and mobile navigation patterns
    Uses PIFINDER_HOMEPAGE environment variable or defaults to localhost:8080
    """
    driver.get(get_homepage_url())

    # Wait for the page to load by checking for the navigation
    WebDriverWait(driver, 10).until(
        EC.presence_of_element_located((By.TAG_NAME, "nav"))
    )

    # The mobile menu opens with the menu button. On a desktop the link is in
    # the bar or in one of its dropdowns.
    hamburger = driver.find_element(By.CLASS_NAME, "sidenav-trigger")
    if hamburger.is_displayed():
        hamburger.click()
        selector = f"#nav-mobile a[href='{page_path}']"
    else:
        selector = (
            f".hide-on-med-and-down a[href='{page_path}'], "
            f".dropdown-content a[href='{page_path}']"
        )
    page_link = WebDriverWait(driver, 5).until(
        EC.presence_of_element_located((By.CSS_SELECTOR, selector))
    )
    # Use JS click: Safari's sidenav animation may not be complete, and a
    # link in a closed dropdown is not visible.
    driver.execute_script("arguments[0].click();", page_link)


def login_with_password(driver, password="solveit"):
    """
    Helper function to handle password authentication
    """
    # Wait for login page to load
    WebDriverWait(driver, 10).until(EC.presence_of_element_located((By.ID, "password")))

    # Enter the password
    password_field = driver.find_element(By.ID, "password")
    password_field.send_keys(password)

    # Submit the login form
    login_button = driver.find_element(By.CSS_SELECTOR, "button[type='submit']")
    login_button.click()


def recursive_dict_compare(actual, expected):
    """
    Recursively compare expected dict values with actual response data
    """
    for key, expected_value in expected.items():
        assert (
            key in actual
        ), f"Expected key '{key}' not found in response. Available keys: {list(actual.keys())}"

        actual_value = actual[key]

        if isinstance(expected_value, dict):
            assert isinstance(
                actual_value, dict
            ), f"Expected '{key}' to be a dict, but got {type(actual_value)}"
            recursive_dict_compare(actual_value, expected_value)
        elif isinstance(expected_value, list):
            assert isinstance(
                actual_value, list
            ), f"Expected '{key}' to be a list, but got {type(actual_value)}"
            assert (
                len(actual_value) == len(expected_value)
            ), f"Expected '{key}' list length {len(expected_value)}, got {len(actual_value)}"
            for i, (actual_item, expected_item) in enumerate(
                zip(actual_value, expected_value)
            ):
                if isinstance(expected_item, dict):
                    recursive_dict_compare(actual_item, expected_item)
                else:
                    assert (
                        actual_item == expected_item
                    ), f"Expected '{key}[{i}]' to be {expected_item}, got {actual_item}"
        else:
            assert (
                actual_value == expected_value
            ), f"Expected '{key}' to be {expected_value}, got {actual_value}"
